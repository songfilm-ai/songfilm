// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Clock, History, Loader2, Trash2, X } from "lucide-react";
import { mixApi } from "../../api";
import { buildMixAttempts, type MixAttempt } from "../../lib/mixHelpers";
import type { MixJob } from "../../types";

interface MixHistoryModalProps {
  onClose: () => void;
  onResume: (attempt: MixAttempt<MixJob>) => void;
}

export const MixHistoryModal: React.FC<MixHistoryModalProps> = ({ onClose, onResume }) => {
  const [attempts, setAttempts] = useState<Array<MixAttempt<MixJob>>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const entries = await mixApi.listJobs();
      setAttempts(buildMixAttempts(entries));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load mix history.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const handleDelete = async (jobId: string) => {
    setDeletingId(jobId);
    try {
      await mixApi.deleteJob(jobId);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete mix job.");
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Audio Mix History"
      className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4 z-50"
    >
      <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl max-w-lg w-full shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between gap-2 px-5 py-4 border-b border-[#2E2B26]">
          <div className="flex items-center gap-2 text-sm font-bold text-[#F4EFE6]">
            <History className="w-4 h-4 text-[#2DD4BF]" />
            Recent Audio Mixes
          </div>
          <button
            type="button"
            aria-label="Close mix history"
            onClick={onClose}
            className="p-1 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#26231F] cursor-pointer transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="max-h-[60vh] overflow-y-auto p-4 space-y-2.5">
          {loading && (
            <div className="py-10 text-center text-xs text-[#A8A095] flex items-center justify-center gap-2">
              <Loader2 className="w-4 h-4 animate-spin text-[#F26430]" /> Loading history…
            </div>
          )}

          {!loading && error && (
            <div className="p-3 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs flex items-center justify-between gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void load()}
                className="underline font-semibold cursor-pointer"
              >
                Retry
              </button>
            </div>
          )}

          {!loading && !error && attempts.length === 0 && (
            <p className="py-10 text-center text-xs text-[#A8A095]">
              No audio mixes yet. Plan and render a mix to see it here.
            </p>
          )}

          {!loading &&
            attempts.map((attempt) => {
              const modeText =
                attempt.mixMode === "junction"
                  ? "2-track mix"
                  : attempt.trackCount
                    ? `${attempt.trackCount}-track setlist`
                    : "setlist mix";
              const canOpen =
                attempt.stage === "done" ||
                attempt.stage === "reviewing" ||
                attempt.stage === "processing";
              const actionLabel =
                attempt.stage === "done"
                  ? "Open"
                  : attempt.stage === "reviewing"
                    ? "Review"
                    : "Inspect";

              return (
                <div
                  key={attempt.entry.id}
                  className="flex items-center justify-between gap-3 rounded-xl border border-[#2E2B26] bg-[#12110F] p-3.5"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="text-xs font-semibold text-[#F4EFE6] capitalize truncate">
                      {(attempt.profileName ?? "mix").replace(/_/g, " ")} · {modeText}
                    </div>
                    <div className="flex items-center gap-2 text-[11px] text-[#A8A095]">
                      <Clock className="w-3 h-3" />
                      <span>{new Date(attempt.createdAt).toLocaleString()}</span>
                      <span>·</span>
                      {attempt.stage === "done" && (
                        <span className="text-[#2DD4BF] font-medium">Ready</span>
                      )}
                      {attempt.stage === "reviewing" && (
                        <span className="text-[#F8C85C] font-medium">Awaiting review</span>
                      )}
                      {attempt.stage === "processing" && (
                        <span className="text-[#FFB394] font-medium">Processing…</span>
                      )}
                      {attempt.stage === "failed" && (
                        <span className="text-[#F6A6A1] font-medium inline-flex items-center gap-1">
                          <AlertTriangle className="w-3 h-3 text-[#E5534B]" /> Failed
                        </span>
                      )}
                    </div>
                    {attempt.stage === "failed" && attempt.entry.error && (
                      <p className="text-[11px] text-[#F6A6A1]/90 truncate">{attempt.entry.error}</p>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    {canOpen && (
                      <button
                        type="button"
                        onClick={() => onResume(attempt)}
                        className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] hover:border-[#F26430]/50 text-[#F4EFE6] text-xs font-semibold cursor-pointer transition"
                      >
                        {actionLabel}
                      </button>
                    )}
                    {attempt.stage !== "processing" && (
                      <button
                        type="button"
                        title="Delete mix job"
                        disabled={deletingId === attempt.entry.id}
                        onClick={() => void handleDelete(attempt.entry.id)}
                        className="p-1.5 rounded-lg text-[#948C82] hover:text-[#E5534B] hover:bg-[#26231F] cursor-pointer disabled:opacity-40 transition"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
        </div>
      </div>
    </div>
  );
};
