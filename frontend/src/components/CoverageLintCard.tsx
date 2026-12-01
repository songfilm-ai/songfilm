// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { AlertTriangle, Plus, RefreshCw } from "lucide-react";
import { api } from "../api";
import { buildPropFromFinding } from "../lib/propHelpers";
import type { CoverageFinding, ProjectDetail } from "../types";
import { shotList } from "../lib/friendlyLabels";

export interface CoverageLintCardProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail) => void;
  disabled?: boolean;
}

export const CoverageLintCard: React.FC<CoverageLintCardProps> = ({
  project,
  onUpdated,
  disabled = false,
}) => {
  const [findings, setFindings] = useState<CoverageFinding[]>([]);
  const [loading, setLoading] = useState(false);
  const [creatingNoun, setCreatingNoun] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const propsSignature = JSON.stringify(project.manifest?.visual_bible?.props ?? []);

  const loadLint = async (signal?: { cancelled: boolean }) => {
    if (!project.manifest) {
      setFindings([]);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.fetchAssetsLint(project.id);
      if (!signal?.cancelled) {
        setFindings(res.findings);
      }
    } catch (err) {
      if (!signal?.cancelled) {
        setError(err instanceof Error ? err.message : "Failed to run coverage lint");
      }
    } finally {
      if (!signal?.cancelled) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    const signal = { cancelled: false };
    void loadLint(signal);
    return () => {
      signal.cancelled = true;
    };
  }, [project.id, project.updated_at, propsSignature]);

  if (!project.manifest || (findings.length === 0 && !error)) {
    return null;
  }

  const handleCreateProp = async (finding: CoverageFinding) => {
    if (!project.manifest) return;
    setCreatingNoun(finding.noun);
    setError(null);
    try {
      const existingProps = project.manifest.visual_bible.props ?? [];
      const newProp = buildPropFromFinding(
        { noun: finding.noun, sections: finding.sections },
        existingProps
      );
      const updated = await api.updateBible(project.id, {
        props: [...existingProps, newProp],
      });
      onUpdated(updated);
      const refreshed = await api.fetchAssetsLint(project.id);
      setFindings(refreshed.findings);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not create prop for '${finding.noun}'`);
    } finally {
      setCreatingNoun(null);
    }
  };

  return (
    <div className="bg-[#1D1B18] border border-[#F0A500]/40 rounded-2xl p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-semibold text-[#F8C85C]">
          <AlertTriangle className="w-4 h-4 text-[#F0A500] shrink-0" />
          <span>
            Things that appear in several shots ({findings.length}): lock their look to keep them
            consistent
          </span>
        </div>
        <button
          type="button"
          disabled={loading || disabled}
          onClick={() => void loadLint()}
          className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#D8D1C6] hover:border-[#47423A] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
        >
          <RefreshCw className={`w-3 h-3 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="p-2.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-[11px]">
          {error}
        </div>
      )}

      <div className="space-y-2">
        {findings.map((f) => {
          const previewShots = shotList(f.shot_ids.slice(0, 5));
          const extraShots = f.shot_ids.length > 5 ? ` +${f.shot_ids.length - 5} more` : "";
          const isCreating = creatingNoun === f.noun;
          return (
            <div
              key={`${f.entity_kind}:${f.noun}`}
              className="p-3 rounded-xl bg-[#12110F] border border-[#2E2B26] flex flex-wrap items-center justify-between gap-3 text-xs"
            >
              <div className="space-y-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-[#F4EFE6]">{f.noun}</span>
                  <span className="px-1.5 py-0.5 rounded bg-[#26231F] text-[10px] text-[#D8D1C6] font-mono">
                    {f.count} shots
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                      f.declared
                        ? "bg-[#2DD4BF]/15 border border-[#2DD4BF]/35 text-[#6CE5D7]"
                        : "bg-[#F0A500]/15 border border-[#F0A500]/35 text-[#F8C85C]"
                    }`}
                  >
                    {f.declared ? (f.locked ? "Locked" : "Not locked yet") : "Undeclared"}
                  </span>
                </div>
                <div className="text-[11px] text-[#A8A095]">
                  {f.sections.length > 0 && <span>Sections: {f.sections.join(", ")} · </span>}
                  <span>
                    <span className="text-[#D8D1C6]">{previewShots}</span>
                    {extraShots}
                  </span>
                </div>
              </div>

              {!f.declared && (
                <button
                  type="button"
                  disabled={disabled || creatingNoun !== null}
                  onClick={() => void handleCreateProp(f)}
                  className="px-3 py-1.5 rounded-xl bg-[#F0A500] hover:bg-[#FFB82B] text-[#141311] text-[11px] font-bold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50 shrink-0"
                >
                  <Plus className="w-3.5 h-3.5" />
                  {isCreating ? "Creating..." : "Create prop"}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
};
