export type {
  OutputTarget,
  OutputTargetState,
  OutputTargetStatus,
  OutputVerse,
} from "./types";
export { referenceLabel, slideFromVerse, verseFromSlide } from "./types";
export { OverlayTarget, OVERLAY_TARGET_ID } from "./overlayTarget";
export { ProjectorTarget, PROJECTOR_TARGET_ID } from "./projectorTarget";
export {
  OutputTargetRegistry,
  enabledSettingKey,
  outputTargets,
  registerDefaultTargets,
  settingAsBool,
} from "./registry";
