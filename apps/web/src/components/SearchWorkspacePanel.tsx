"use client";

/**
 * Search section — three sub-surfaces under the one workspace section (Phase 3).
 *
 * * Search — the existing evidence surface (documents + cited hybrid search).
 * * Query editor — parameterised-SQL templates, saved queries, history, export.
 * * Notebooks — notebooks with executable cells.
 *
 * The 9 workspace sections stay fixed; the query editor and notebooks live here
 * because they are the working surfaces for asking questions of the evidence,
 * not separate top-level sections.
 */
import { useState } from "react";

import { EvidencePanel } from "@/components/EvidencePanel";
import { NotebookPanel } from "@/components/NotebookPanel";
import { QueryEditorPanel } from "@/components/QueryEditorPanel";

import type { SearchTab } from "@/lib/search-tab";

const TABS: { key: SearchTab; label: string }[] = [
  { key: "search", label: "Search" },
  { key: "query", label: "Query editor" },
  { key: "notebooks", label: "Notebooks" },
];

export function SearchWorkspacePanel({
  engagementId,
  initialTab,
}: {
  engagementId: string;
  initialTab?: SearchTab;
}) {
  const [tab, setTab] = useState<SearchTab>(initialTab ?? "search");
  return (
    <div className="panel-stack">
      <div role="tablist" aria-label="Search surfaces">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "search" && <EvidencePanel engagementId={engagementId} />}
      {tab === "query" && <QueryEditorPanel engagementId={engagementId} />}
      {tab === "notebooks" && <NotebookPanel engagementId={engagementId} />}
    </div>
  );
}
