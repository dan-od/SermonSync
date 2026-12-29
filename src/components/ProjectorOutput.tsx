import { DEFAULT_TRANSITIONS } from "../lib/transitions";
import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

import { postProjectorChannelMessage, subscribeProjectorChannel } from "../lib/projectorChannel";
import { useTemplateStore } from "../stores/templateStore";
import { ProjectorView } from "./ProjectorView";
import type { ProjectorAudioProgress, ProjectorOutputSnapshot } from "../types/state";

const EMPTY_SNAPSHOT: ProjectorOutputSnapshot = {
  slide: null,
  media: null,
  overlays: [],
  feedOverride: "black",
  overlayMode: "widescreen",
  theme: "cross",
  transitions: DEFAULT_TRANSITIONS,
  logo: { src: null, fit: "contain" },
  playback: { playing: true, looping: true, seekTime: null, seekRevision: 0 },
  showVersionOnReference: true,
};

function snapshotKey(snapshot: ProjectorOutputSnapshot) {
  const slide = snapshot.slide;
  return [
    snapshot.feedOverride,
    JSON.stringify(snapshot.media ?? null),
    JSON.stringify(snapshot.overlays ?? []),
    snapshot.overlayMode,
    snapshot.theme,
    slide?.reference.book ?? "",
    slide?.reference.chapter ?? "",
    slide?.reference.verse ?? "",
    slide?.version ?? "",
    slide?.text ?? "",
    JSON.stringify(snapshot.transitions),
    snapshot.logo?.src ?? "",
    snapshot.logo?.fit ?? "",
    JSON.stringify(snapshot.playback),
  ].join("|");
}

/**
 * SS-091: the way back out of the output window.
 *
 * The projector has no chrome by design — a congregation must never see a
 * title bar — and since it now takes the whole display on macOS it can cover
 * the operator's own screen when there is only one. Escape closes it; the
 * operator console already watches for that close and returns its output
 * status to "closed", so the Output Window menu item and the projector desk
 * both come back to life on their own.
 *
 * The hint is shown for a few seconds when the window opens and then never
 * again, so it cannot end up projected over a service.
 */
function useProjectorEscape(): boolean {
  const [showHint, setShowHint] = useState(true);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      void getCurrentWindow().close().catch(() => undefined);
    };
    window.addEventListener("keydown", onKeyDown);
    const hintTimer = window.setTimeout(() => setShowHint(false), 4000);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.clearTimeout(hintTimer);
    };
  }, []);

  return showHint;
}

function ProjectorEscapeHint() {
  return (
    <div
      aria-hidden="true"
      style={{
        position: "fixed",
        bottom: 24,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 9999,
        padding: "8px 16px",
        borderRadius: 999,
        background: "rgba(0, 0, 0, 0.62)",
        color: "rgba(255, 255, 255, 0.86)",
        fontFamily: "var(--font-mono, ui-monospace, monospace)",
        fontSize: 11,
        letterSpacing: "0.06em",
        pointerEvents: "none",
      }}
    >
      PRESS ESC TO CLOSE THE OUTPUT WINDOW
    </div>
  );
}

export function ProjectorOutput() {
  const showEscapeHint = useProjectorEscape();
  const [snapshot, setSnapshot] = useState<ProjectorOutputSnapshot>(EMPTY_SNAPSHOT);
  const [audioProgress, setAudioProgress] = useState<ProjectorAudioProgress | null>(null);
  const activeOverlay = snapshot.overlays?.at(-1);
  const snapshotKeyRef = useRef(snapshotKey(EMPTY_SNAPSHOT));
  const initializeTemplates = useTemplateStore((state) => state.initialize);
  const reloadTemplates = useTemplateStore((state) => state.reload);

  useEffect(() => {
    let active = true;
    const unsubscribe = subscribeProjectorChannel((message) => {
      if (!active) return;
      if (message.type === "templates-changed") {
        void reloadTemplates();
        return;
      }
      if (message.type === "audio-progress") {
        setAudioProgress(message.progress);
        return;
      }
      if (message.type !== "state") return;
      const incoming = message.snapshot;
      if (incoming.revision !== undefined) postProjectorChannelMessage({ type: "ack", revision: incoming.revision });
      const nextKey = snapshotKey(incoming);
      if (nextKey === snapshotKeyRef.current) return;
      snapshotKeyRef.current = nextKey;
      setSnapshot(incoming);
    });

    // Announce readiness as soon as the channel is registered. Template
    // loading can take longer and must not delay the current LIVE state.
    postProjectorChannelMessage({ type: "ready" });
    void initializeTemplates().catch((error: unknown) => console.error("Could not load projector templates", error));

    return () => {
      active = false;
      unsubscribe();
    };
  }, [initializeTemplates, reloadTemplates]);

  return (
    <main style={{ width: "100vw", height: "100vh", minWidth: 0, minHeight: 0, display: "flex", flexDirection: "column", overflow: "hidden", background: "#000", contain: "layout paint", isolation: "isolate", userSelect: "none", pointerEvents: "none" }}>
      <ProjectorView
        title="PROJECTOR OUTPUT"
        slide={snapshot.slide}
        media={snapshot.media}
        overlays={activeOverlay ? [activeOverlay] : []}
        feedOverride={snapshot.feedOverride}
        overlayMode={snapshot.overlayMode}
        theme={snapshot.theme}
        showVersionOnReference={snapshot.showVersionOnReference ?? true}
        isLive={snapshot.feedOverride === "live" && (snapshot.slide !== null || snapshot.media !== null || Boolean(snapshot.overlays?.length))}
        fontSizePx={48}
        chrome={false}
        transitions={snapshot.transitions}
        logo={snapshot.logo}
        playback={snapshot.playback}
        audioProgress={audioProgress?.path === snapshot.media?.path ? audioProgress : null}
      />
      {showEscapeHint ? <ProjectorEscapeHint /> : null}
    </main>
  );
}
