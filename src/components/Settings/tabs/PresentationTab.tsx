import { IconLayout } from "../icons";
import { ChipEditor, SectionIntro, SelectRow, SettingsCard } from "../primitives";
import { ToggleRow } from "../rowPrimitives";
import { useProjectorStore } from "../../../stores/projectorStore";
import type { SettingsPanelState } from "../types";

interface PresentationTabProps {
  panelState: SettingsPanelState;
  onPanelChange: <K extends keyof SettingsPanelState>(key: K, value: SettingsPanelState[K]) => void;
}

const FALLBACK_VERSIONS = ["ENGLISHNKJ"];

export function PresentationTab({ panelState, onPanelChange }: PresentationTabProps) {
  // SS-081b: a projector display option, so it lives on the store the snapshot
  // is built from rather than in the settings panel's own draft state.
  const showVersionOnReference = useProjectorStore((s) => s.showVersionOnReference);
  const setShowVersionOnReference = useProjectorStore((s) => s.setShowVersionOnReference);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-6)" }}>
      <SectionIntro
        title="Basic Presentation"
        description="Manual verse search and simple text slides — the fallback path for when the AI misses a reference, and everything a brand-new church plant needs to run a full service (PRD §5.3)."
      />

      <SettingsCard icon={<IconLayout />} title="Simple Text Slide Groups" subtitle="Categorize quick announcement slides">
        <ChipEditor
          items={panelState.slideGroups}
          onAdd={(value) => onPanelChange("slideGroups", [...panelState.slideGroups, value])}
          onRemove={(value) => onPanelChange("slideGroups", panelState.slideGroups.filter((g) => g !== value))}
          placeholder="e.g. Communion, Baptism..."
        />
      </SettingsCard>

      <SettingsCard icon={<IconLayout />} title="Manual Verse Search">
        <SelectRow
          label="Fallback display version"
          value={panelState.manualSearchFallbackVersion}
          options={FALLBACK_VERSIONS.map((v) => ({ value: v, label: v }))}
          onChange={(value) => onPanelChange("manualSearchFallbackVersion", value)}
          hint="Used when typing a reference manually to display it (fallback for when AI misses)."
        />
      </SettingsCard>

      <SettingsCard icon={<IconLayout />} title="Projected Reference Line">
        <ToggleRow
          label="Show the translation"
          description={'Projects "Luke 11:4 \u00b7 NIV" instead of "Luke 11:4", so the congregation can see which translation is on the screen. Templates that already place a version of their own are unaffected.'}
          checked={showVersionOnReference}
          onChange={setShowVersionOnReference}
        />
      </SettingsCard>

    </div>
  );
}
