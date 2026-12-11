"use client";

/**
 * Tab strip for the workspace shell — pure presentational: the shell owns
 * tab state (open/close/persist), this component only renders it. Tabs are
 * routes (see `@/lib/workspace`): selecting one navigates, closing one
 * navigates to the nearest remaining tab. Keyboard-first: tabs are buttons
 * (natively focusable, Enter/Space to activate), the close control is a
 * separate button with its own label so a screen reader never announces
 * "close" as the tab itself. WCAG AA: the active tab is marked
 * `aria-selected` and distinguished by more than colour (underline + weight).
 */
import React from "react";
import { X } from "lucide-react";

import type { WorkspaceTab } from "@/lib/workspace";

export function WorkspaceTabs({
  tabs,
  activeKey,
  onSelect,
  onClose,
}: {
  tabs: readonly WorkspaceTab[];
  activeKey: WorkspaceTab["key"];
  onSelect: (tab: WorkspaceTab) => void;
  onClose: (tab: WorkspaceTab) => void;
}) {
  return (
    <div className="workspace-tabs" role="tablist" aria-label="Open workspace documents">
      {tabs.map((tab) => {
        const active = tab.key === activeKey;
        return (
          <div key={tab.key} className={`workspace-tab${active ? " workspace-tab-active" : ""}`} role="presentation">
            <button
              type="button"
              role="tab"
              aria-selected={active}
              className="workspace-tab-button"
              onClick={() => onSelect(tab)}
            >
              {tab.label}
            </button>
            <button
              type="button"
              className="workspace-tab-close"
              aria-label={`Close ${tab.label} tab`}
              title={`Close ${tab.label}`}
              onClick={() => onClose(tab)}
            >
              <X size={13} strokeWidth={2} aria-hidden="true" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
