/** Phase 6: row windowing for long tables (`src/lib/virtualization.ts`). */
import { describe, expect, it } from "vitest";

import { visibleWindow } from "../src/lib/virtualization";

describe("visibleWindow", () => {
  it("returns the whole table when it fits in the viewport", () => {
    const win = visibleWindow({
      total: 10,
      scrollTop: 0,
      rowHeight: 45,
      viewportHeight: 480,
    });
    expect(win.start).toBe(0);
    expect(win.end).toBe(10);
    expect(win.topSpacer).toBe(0);
    expect(win.bottomSpacer).toBe(0);
  });

  it("windows around the scroll position with overscan", () => {
    const win = visibleWindow({
      total: 100,
      scrollTop: 450,
      rowHeight: 45,
      viewportHeight: 480,
      overscan: 5,
    });
    // First visible row is 10 (450/45); overscan pulls the start to 5.
    expect(win.start).toBe(5);
    // Last visible row is ceil((450+480)/45)=21; overscan pushes end to 26.
    expect(win.end).toBe(26);
    expect(win.topSpacer).toBe(5 * 45);
    expect(win.bottomSpacer).toBe((100 - 26) * 45);
  });

  it("clamps at the end of the table", () => {
    const win = visibleWindow({
      total: 20,
      scrollTop: 900,
      rowHeight: 45,
      viewportHeight: 480,
    });
    expect(win.end).toBe(20);
    expect(win.bottomSpacer).toBe(0);
  });

  it("returns an empty window for an empty table", () => {
    expect(
      visibleWindow({ total: 0, scrollTop: 0, rowHeight: 45, viewportHeight: 480 }),
    ).toEqual({ start: 0, end: 0, topSpacer: 0, bottomSpacer: 0 });
  });

  it("spacers always sum to the hidden rows' height", () => {
    const total = 1000;
    const rowHeight = 45;
    const win = visibleWindow({
      total,
      scrollTop: 1234,
      rowHeight,
      viewportHeight: 480,
    });
    expect(win.topSpacer + win.bottomSpacer).toBe(
      (total - (win.end - win.start)) * rowHeight,
    );
  });
});
