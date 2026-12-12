import { describe, expect, it } from "vitest";
import { referenceLineLabel } from "../../components/projectorView/slideUtils";
import type { ProjectorSlide } from "../../types/state";

const slide = (version: string): ProjectorSlide => ({
  reference: { book: "Luke", chapter: 11, verse: 4 },
  text: "And forgive us our sins",
  version,
});

describe("projected reference line (SS-081b)", () => {
  it("names the translation when the display option is on", () => {
    expect(referenceLineLabel(slide("NIV"), true)).toBe("Luke 11:4 · NIV");
  });

  it("is the bare reference when the option is off", () => {
    expect(referenceLineLabel(slide("NIV"), false)).toBe("Luke 11:4");
  });

  it("defaults to on, because that is the shipped setting", () => {
    expect(referenceLineLabel(slide("NIV"))).toBe("Luke 11:4 · NIV");
  });

  it("never projects a dangling separator when the slide has no version", () => {
    // A slide built outside the scripture path (a typed text slide) carries no
    // version; "Luke 11:4 ·" on a screen in front of a congregation is worse
    // than no version at all.
    expect(referenceLineLabel(slide(""), true)).toBe("Luke 11:4");
    expect(referenceLineLabel(slide("   "), true)).toBe("Luke 11:4");
  });
});
