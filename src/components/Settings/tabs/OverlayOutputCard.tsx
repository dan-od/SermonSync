import { useCallback, useEffect, useState } from "react";

import { copyToClipboard } from "../../../lib/clipboard";
import { OVERLAY_TARGET_ID, outputTargets } from "../../../lib/outputTargets";
import { getOverlayUrls, type OverlayUrlsResponse } from "../../../lib/sidecarClient";
import { IconMonitor } from "../icons";
import { InfoBanner, SettingsCard, StatusPill, ToggleRow } from "../primitives";

/**
 * SS-088: the browser-source overlay, with its URL ready to paste.
 *
 * The LAN address matters as much as the loopback one: OBS usually runs on a
 * different computer from the one listening to the service, and `127.0.0.1`
 * is the single address that is guaranteed not to work there.
 */
export function OverlayOutputCard() {
  const [urls, setUrls] = useState<OverlayUrlsResponse | null>(null);
  const [enabled, setEnabled] = useState(
    () => outputTargets.get(OVERLAY_TARGET_ID)?.enabled ?? false,
  );
  const [copied, setCopied] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getOverlayUrls()
      .then((result) => { if (active) { setUrls(result); setError(null); } })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : String(reason));
      });
    const unsubscribe = outputTargets.subscribe(() => {
      setEnabled(outputTargets.get(OVERLAY_TARGET_ID)?.enabled ?? false);
    });
    return () => { active = false; unsubscribe(); };
  }, []);

  const copy = useCallback((label: string, value: string) => {
    void copyToClipboard(value).then((ok) => {
      setCopied(ok ? label : null);
      if (!ok) setError("Could not copy to the clipboard — select the URL and copy it by hand.");
      window.setTimeout(() => setCopied(null), 2000);
    });
  }, []);

  const toggle = useCallback((value: boolean) => {
    setEnabled(value);
    void outputTargets.setEnabled(OVERLAY_TARGET_ID, value);
  }, []);

  return (
    <SettingsCard
      icon={<IconMonitor />}
      title="Browser Source Overlay"
      subtitle="A transparent page any streaming tool can take as a URL"
      badge={enabled
        ? <StatusPill tone="success" label="Enabled" />
        : <StatusPill tone="neutral" label="Off" />}
    >
      <ToggleRow
        label="Send live verses to the overlay"
        description="Add the URL below as a Browser source in OBS, vMix, Resolume or Companion."
        checked={enabled}
        onChange={toggle}
      />
      {urls ? (
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-3)" }}>
          <UrlRow label="Overlay URL" value={urls.local_url} copied={copied} onCopy={copy} />
          {urls.lan_url ? (
            <>
              <UrlRow
                label="On this network"
                hint="For OBS on another computer."
                value={urls.lan_url}
                copied={copied}
                onCopy={copy}
              />
              {urls.lan_reachable ? null : (
                <InfoBanner tone="warning">
                  SermonSync currently listens on this computer only, so the network
                  URL will not answer from another machine yet. Run OBS on this
                  computer for now.
                </InfoBanner>
              )}
            </>
          ) : (
            <InfoBanner tone="warning">
              This machine has no address on the local network, so only the loopback URL
              above will work — OBS has to run on this computer.
            </InfoBanner>
          )}
          <UrlRow
            label="Test pattern"
            hint="Renders a sample verse so the source can be positioned before a service."
            value={urls.test_url}
            copied={copied}
            onCopy={copy}
          />
        </div>
      ) : null}
      <InfoBanner>
        Tune it with the query string: <code>?size=44</code>, <code>?align=bottom|centre|top</code>,
        {" "}<code>?maxwidth=80</code>, <code>?theme=light|dark</code>, <code>?ref=on|off</code>,
        {" "}<code>?version=on|off</code>. The background is transparent — leave the OBS source's
        custom CSS empty and do not add a colour key.
      </InfoBanner>
      {error ? <InfoBanner tone="warning">{error}</InfoBanner> : null}
    </SettingsCard>
  );
}

interface UrlRowProps {
  label: string;
  hint?: string;
  value: string;
  copied: string | null;
  onCopy: (label: string, value: string) => void;
}

function UrlRow({ label, hint, value, copied, onCopy }: UrlRowProps) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <span style={{ fontSize: "var(--text-xs)", color: "var(--fg-subtle)" }}>{label}</span>
      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
        <code
          style={{
            flex: 1,
            padding: "8px 10px",
            borderRadius: "var(--radius-sm)",
            background: "var(--bg-elevated)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--text-xs)",
            overflowWrap: "anywhere",
          }}
        >
          {value}
        </code>
        <button
          type="button"
          onClick={() => onCopy(label, value)}
          style={{
            padding: "8px 12px",
            borderRadius: "var(--radius-sm)",
            border: "1px solid var(--color-primary)",
            background: "transparent",
            color: "var(--color-primary)",
            fontSize: "var(--text-xs)",
            cursor: "pointer",
            whiteSpace: "nowrap",
          }}
        >
          {copied === label ? "Copied" : "Copy"}
        </button>
      </div>
      {hint ? (
        <span style={{ fontSize: "var(--text-xs)", color: "var(--fg-muted)" }}>{hint}</span>
      ) : null}
    </div>
  );
}
