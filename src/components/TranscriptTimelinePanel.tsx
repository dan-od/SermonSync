import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";

import { seekTestFeed } from "../lib/sidecarClient";
import { clampTime, isEditableTarget, seekStepForKey } from "../lib/testFeedSeek";
import { parseCanonicalReference, segmentTranscriptText } from "../lib/transcriptSegments";
import { useScriptureNavigatorStore } from "../stores/scriptureNavigatorStore";
import { useTestFeedStore } from "../stores/testFeedStore";
import { useTranscriptionStore } from "../stores/transcriptionStore";
import type { TranscriptItem } from "./desktop/uiTypes";
import { TestFeedBar } from "./TestFeedBar";

interface TranscriptTimelinePanelProps {
  items: TranscriptItem[];
  onAddManualTranscript: (text: string) => void;
}

/**
 * SS-081: one transcript line, with a chip wherever Stage 0 named a verse.
 *
 * The chip shows SS-080's canonical form ("Luke 11:1") in place of the words as
 * heard ("Luke 11-1"), because that is the reference the operator is looking
 * for. The raw wording stays on hover: the transcript is a record of what was
 * said, and quietly rewriting it would hide a mishearing rather than show it.
 */
function TranscriptLine({
  item,
  onOpenReference,
}: {
  item: TranscriptItem;
  onOpenReference: (reference: { book: string; chapter: number; verse: number; verseEnd?: number | null }) => void;
}) {
  const segments = segmentTranscriptText(item.text, item.references);

  return (
    <span>
      {segments.map((segment, index) => {
        if (segment.kind === "text") {
          return <span key={index}>{segment.value}</span>;
        }

        const parsed = parseCanonicalReference(segment.span.reference);
        if (!parsed) {
          // Nothing to open: show the canonical text without pretending it is
          // a control.
          return <span key={index}>{segment.span.reference}</span>;
        }

        return (
          <button
            key={index}
            type="button"
            title={`Heard as "${segment.value}"`}
            onClick={() => onOpenReference(parsed)}
            style={{
              font: "inherit",
              margin: "0 2px",
              padding: "0 4px",
              borderRadius: "var(--radius-sm)",
              border: "1px solid var(--color-primary)",
              background: "var(--color-primary-muted)",
              color: "var(--fg-base)",
              cursor: "pointer",
            }}
          >
            {segment.span.reference}
          </button>
        );
      })}
    </span>
  );
}

export function TranscriptTimelinePanel({
  items,
  onAddManualTranscript,
}: TranscriptTimelinePanelProps) {
  const interimText = useTranscriptionStore((state) => state.latestPartial);
  // SS-081: a chip opens its reference in the Scriptures panel, exactly as a
  // suggestion card does.
  const openReference = useScriptureNavigatorStore((state) => state.openReference);
  const [manualText, setManualText] = useState("");
  const displayedItems = items;
  const viewportRef = useRef<HTMLDivElement | null>(null);

  const totalEvents = items.length;

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) {
      return;
    }

    // Newest entries are prepended, so auto-scroll keeps at top.
    viewport.scrollTop = 0;
  }, [displayedItems]);

  // SS-075: ←/→ seek a playing test feed 5 s (Shift: 30 s) while focus is
  // anywhere in the panel, except in a field that uses the arrows itself.
  const onPanelKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = seekStepForKey(event);
    if (step === null || isEditableTarget(event.target)) return;
    const { status, duration } = useTestFeedStore.getState();
    if (status?.state !== "playing") return;
    event.preventDefault();
    seekTestFeed(clampTime(status.position + step, duration)).catch((error: unknown) => {
      console.warn("test feed seek failed", error);
    });
  };

  return (
    <div
      tabIndex={-1}
      onKeyDown={onPanelKeyDown}
      style={{
        height: "100%",
        outline: "none",
        minHeight: 0,
        display: "flex",
        flexDirection: "column",
        gap: "var(--space-2)",
        background: "var(--bg-surface)",
        border: "none",
        borderRadius: "var(--radius-lg)",
        padding: "var(--space-3)",
        boxShadow: "var(--shadow-sm)",
      }}
    >
      <style>{`
        .ss-transcript-enter {
          animation: ssTranscriptEnter 260ms cubic-bezier(0.22, 1, 0.36, 1) both;
        }

        @keyframes ssTranscriptEnter {
          from {
            opacity: 0;
            transform: translateY(10px) scale(0.985);
            filter: blur(1.5px);
          }
          to {
            opacity: 1;
            transform: translateY(0) scale(1);
            filter: blur(0);
          }
        }

      `}</style>

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "var(--space-2)", minHeight: "28px" }}>
        <div>
          <div
            style={{
              fontFamily: "var(--font-mono)",
                fontSize: "10px",
              letterSpacing: "0.08em",
              color: "var(--fg-base)",
              fontWeight: 700,
              textTransform: "uppercase",
            }}
          >
            ⌽ INGESTION TIMELINE
          </div>
        </div>
        <div
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "10px",
            color: "var(--color-primary)",
            fontWeight: 700,
            letterSpacing: "0.06em",
          }}
        >
          {`${totalEvents} EVENTS`}
        </div>
      </div>

      <TestFeedBar />

      <div style={{ height: "1px", background: "var(--border-base)" }} />

      <form
        onSubmit={(event) => {
          event.preventDefault();
          const text = manualText.trim();
          if (!text) {
            return;
          }
          onAddManualTranscript(text);
          setManualText("");
        }}
        style={{ display: "flex", gap: "var(--space-2)", alignItems: "center" }}
      >
        <input
          value={manualText}
          onChange={(event) => setManualText(event.target.value)}
          placeholder="Type or inject transcript (e.g. John 3:16)..."
          style={{
            flex: 1,
            minWidth: 0,
            background: "var(--bg-elevated)",
            color: "var(--fg-base)",
            border: "none",
            outline: "none",
            borderRadius: "var(--radius-md)",
            padding: "9px 11px",
            fontSize: "13px",
          }}
        />
        <button
          type="submit"
          style={{
            width: "36px",
            height: "36px",
            border: "none",
            background: "var(--color-primary)",
            color: "white",
            borderRadius: "999px",
            padding: 0,
            fontFamily: "var(--font-mono)",
            fontSize: "15px",
            cursor: "pointer",
          }}
        >
          ➤
        </button>
      </form>

      <div
        ref={viewportRef}
        className="scripture-scroll-pane"
        style={{
          flex: 1,
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          gap: "3px",
          paddingRight: "2px",
          paddingBottom: "2px",
          overscrollBehaviorY: "contain",
        }}
      >
        {interimText ? (
          <div
            style={{
              background: "var(--bg-elevated)",
              padding: "5px 8px",
              borderRadius: 0,
              flexShrink: 0,
              opacity: 0.72,
              borderLeft: "2px solid var(--color-primary)",
            }}
          >
            <div style={{ fontFamily: "var(--font-mono)", fontSize: "11px", lineHeight: 1.34, color: "var(--fg-base)" }}>
              <span style={{ color: "var(--fg-subtle)" }}>········ </span>
              <strong style={{ color: "var(--color-primary)" }}>[HEARING]</strong>{" "}
              <span style={{ fontStyle: "italic" }}>{interimText}</span>
            </div>
          </div>
        ) : null}

        {displayedItems.map((item) => (
          <div
            key={item.id}
            className="ss-transcript-enter"
            style={{
              background: "var(--bg-elevated)",
              padding: "5px 8px",
              borderRadius: 0,
              flexShrink: 0,
            }}
          >
            <div style={{ fontFamily: "var(--font-mono)", fontSize: "11px", lineHeight: 1.34, color: "var(--fg-base)" }}>
              <span style={{ color: "var(--fg-subtle)" }}>{item.timestamp} </span>
              <strong style={{ color: "var(--color-primary)" }}>[SPEECH]</strong>{" "}
              <TranscriptLine item={item} onOpenReference={openReference} />
            </div>
          </div>
        ))}

      </div>
    </div>
  );
}
