"""Enumerate Vulkan devices (SS-090).

whisper.cpp's Vulkan backend needs a usable Vulkan device. Enumeration answers
only "is there one at all, and which" — never "is it fast", and not reliably
"does it work": a stale or broken driver happily enumerates and then fails at
device creation, or at the first dispatch. The measured race in
``backend_probe`` is the usability test; this module decides whether that race
is worth starting.

Two reasons this is deliberately small and deliberately out-of-process:

* It touches ``vulkan-1.dll``, which loads third-party ICDs (the graphics
  driver's own code) into the calling process. That code can and does crash.
  Run in the sidecar's own process, a bad ICD takes the service down at
  startup. ``enumerate_safely()`` runs this module as a subprocess instead, so
  the worst case is a non-zero exit we can log.
* It uses only Vulkan 1.0 calls, whose ABI has been frozen since 2016.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import subprocess
import sys
from dataclasses import asdict, dataclass

logger = logging.getLogger("sermonsync.transcription.vulkan")

VK_SUCCESS = 0
VK_STRUCTURE_TYPE_APPLICATION_INFO = 0
VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO = 1

DEVICE_TYPES = {
    0: "other",
    1: "integrated",
    2: "discrete",
    3: "virtual",
    4: "cpu",
}

# How long the out-of-process enumeration gets. A healthy loader answers in
# well under a second; a wedged driver can block for minutes, and the sidecar
# must not wait on it.
ENUMERATE_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class VulkanDevice:
    index: int
    name: str
    device_type: str
    vendor_id: int
    device_id: int
    api_version: int
    driver_version: int

    @property
    def key(self) -> str:
        """Identity for caching a measured verdict.

        The driver version is part of it on purpose: a driver update can change
        performance enough to be worth re-racing, and it is the thing that
        turns a working device into a broken one.
        """
        return (
            f"vulkan:{self.vendor_id:04x}:{self.device_id:04x}:"
            f"{self.driver_version}:{self.name}"
        )


class _VkApplicationInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("pApplicationName", ctypes.c_char_p),
        ("applicationVersion", ctypes.c_uint32),
        ("pEngineName", ctypes.c_char_p),
        ("engineVersion", ctypes.c_uint32),
        ("apiVersion", ctypes.c_uint32),
    ]


class _VkInstanceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("pApplicationInfo", ctypes.POINTER(_VkApplicationInfo)),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.c_void_p),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.c_void_p),
    ]


class _VkPhysicalDevicePropertiesHead(ctypes.Structure):
    """The front of VkPhysicalDeviceProperties, up to deviceName.

    Everything after it is VkPhysicalDeviceLimits and sparse properties — about
    700 bytes we never read. Mirroring those would be ~110 more fields to keep
    in step for nothing, so the buffer handed to the driver is over-allocated
    and only this head is read back out of it.
    """

    _fields_ = [
        ("apiVersion", ctypes.c_uint32),
        ("driverVersion", ctypes.c_uint32),
        ("vendorID", ctypes.c_uint32),
        ("deviceID", ctypes.c_uint32),
        ("deviceType", ctypes.c_uint32),
        ("deviceName", ctypes.c_char * 256),
    ]


_PROPERTIES_BUFFER_BYTES = 4096


def _load_loader():
    if sys.platform == "win32":
        return ctypes.WinDLL("vulkan-1.dll")
    if sys.platform == "darwin":
        # Vulkan on macOS means MoltenVK, and the Mac path uses mlx-whisper.
        raise RuntimeError("Vulkan is not used on macOS")
    return ctypes.CDLL("libvulkan.so.1")


def enumerate_devices() -> list[VulkanDevice]:
    """Enumerate Vulkan devices in *this* process. Raises on any failure.

    Prefer ``enumerate_safely()`` from the sidecar: this one shares its fate
    with whatever the graphics driver's ICD does.
    """
    vk = _load_loader()
    # Declared, not left to ctypes' defaults: indexing a c_void_p array yields a
    # plain Python int, which ctypes would otherwise narrow to c_int and reject
    # a real 64-bit handle as "int too long to convert".
    vk.vkCreateInstance.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    ]
    vk.vkCreateInstance.restype = ctypes.c_int32
    vk.vkEnumeratePhysicalDevices.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p
    ]
    vk.vkEnumeratePhysicalDevices.restype = ctypes.c_int32
    vk.vkGetPhysicalDeviceProperties.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    vk.vkGetPhysicalDeviceProperties.restype = None
    vk.vkDestroyInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    vk.vkDestroyInstance.restype = None

    app = _VkApplicationInfo(
        sType=VK_STRUCTURE_TYPE_APPLICATION_INFO,
        pNext=None,
        pApplicationName=b"SermonSync",
        applicationVersion=1,
        pEngineName=b"SermonSync",
        engineVersion=1,
        apiVersion=(1 << 22),  # VK_API_VERSION_1_0
    )
    info = _VkInstanceCreateInfo(
        sType=VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        pNext=None,
        flags=0,
        pApplicationInfo=ctypes.pointer(app),
        enabledLayerCount=0,
        ppEnabledLayerNames=None,
        enabledExtensionCount=0,
        ppEnabledExtensionNames=None,
    )

    instance = ctypes.c_void_p()
    rc = vk.vkCreateInstance(ctypes.byref(info), None, ctypes.byref(instance))
    if rc != VK_SUCCESS or not instance:
        raise RuntimeError(f"vkCreateInstance failed (VkResult {rc})")

    try:
        count = ctypes.c_uint32(0)
        rc = vk.vkEnumeratePhysicalDevices(instance, ctypes.byref(count), None)
        if rc != VK_SUCCESS:
            raise RuntimeError(f"vkEnumeratePhysicalDevices failed (VkResult {rc})")
        if count.value == 0:
            return []
        handles = (ctypes.c_void_p * count.value)()
        rc = vk.vkEnumeratePhysicalDevices(instance, ctypes.byref(count), handles)
        # VK_INCOMPLETE (5) would mean the count grew between calls; treat
        # whatever we got as the answer rather than failing the whole probe.
        if rc not in (VK_SUCCESS, 5):
            raise RuntimeError(f"vkEnumeratePhysicalDevices failed (VkResult {rc})")

        devices: list[VulkanDevice] = []
        for i in range(count.value):
            buf = ctypes.create_string_buffer(_PROPERTIES_BUFFER_BYTES)
            vk.vkGetPhysicalDeviceProperties(handles[i], buf)
            head = _VkPhysicalDevicePropertiesHead.from_buffer_copy(
                buf.raw[: ctypes.sizeof(_VkPhysicalDevicePropertiesHead)]
            )
            devices.append(
                VulkanDevice(
                    index=i,
                    name=head.deviceName.decode("utf-8", "replace").strip(),
                    device_type=DEVICE_TYPES.get(head.deviceType, "unknown"),
                    vendor_id=head.vendorID,
                    device_id=head.deviceID,
                    api_version=head.apiVersion,
                    driver_version=head.driverVersion,
                )
            )
        return devices
    finally:
        # Teardown must not mask the result we came for.
        with contextlib.suppress(Exception):  # pragma: no cover
            vk.vkDestroyInstance(instance, None)


def enumerate_safely(timeout: float = ENUMERATE_TIMEOUT_S) -> list[VulkanDevice]:
    """Enumerate out of process. Returns [] on any failure, and never raises.

    A missing loader is the ordinary case on a machine with no Vulkan at all,
    so it is logged at debug. Anything else — a crash, a timeout, a garbled
    answer — is logged at warning, because it means a device may exist that we
    are declining to use.
    """
    if sys.platform == "darwin":
        return []
    cmd = [sys.executable, "-m", "engine.transcription.vulkan_probe", "--json"]
    env = dict(os.environ)
    # The probe must not re-enter the sidecar's own startup.
    env["SERMONSYNC_VULKAN_PROBE"] = "1"
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            env=env,
            cwd=_package_root(),
        )
    except subprocess.TimeoutExpired:
        logger.warning("Vulkan enumeration timed out after %.0fs — assuming no device", timeout)
        return []
    except Exception as exc:
        logger.warning("Vulkan enumeration could not be started (%s)", exc)
        return []

    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        detail = stderr[-1] if stderr else f"exit {proc.returncode}"
        # A driver that crashes the loader exits non-zero rather than printing,
        # which is exactly the failure this subprocess exists to contain.
        logger.warning("Vulkan enumeration failed (%s) — no GPU backend", detail)
        return []
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace"))
        return [VulkanDevice(**d) for d in payload["devices"]]
    except Exception as exc:
        logger.warning("Vulkan enumeration returned unusable output (%s)", exc)
        return []


def _package_root() -> str:
    # engine/transcription/vulkan_probe.py -> the directory holding `engine`
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


# Device types worth running inference on, best first. "other", "virtual" and
# "cpu" are excluded: a CPU Vulkan device (lavapipe, SwiftShader) would be
# slower than faster-whisper's own CPU path with none of its maturity, and a
# virtual device means a VM with no real GPU behind it.
_USABLE_TYPES = ("discrete", "integrated")


def pick_device(devices: list[VulkanDevice]) -> VulkanDevice | None:
    """Choose which enumerated device to try, or None if none is worth trying.

    Not index 0: on this project's own Windows test machine the discrete
    RX 6800S is disabled in Device Manager (code 22) and does not enumerate at
    all, while on a healthy dual-GPU laptop it would enumerate alongside the
    integrated 680M. Ranking by type rather than by index means such a machine
    gets the discrete part, and a machine whose only Vulkan device is a
    software rasteriser gets faster-whisper instead.
    """
    for wanted in _USABLE_TYPES:
        for device in devices:
            if device.device_type == wanted:
                return device
    return None


def _main() -> int:
    try:
        devices = enumerate_devices()
    except Exception as exc:
        print(f"vulkan enumeration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"devices": [asdict(d) for d in devices]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
