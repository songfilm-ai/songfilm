// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import type { ConfigFieldSchema, ProviderMetadata } from "../types";

interface DynamicProviderFormProps {
  provider: ProviderMetadata;
  config: Record<string, unknown>;
  secrets: Record<string, string>;
  clearedSecrets: Record<string, boolean>;
  hasSecrets: Record<string, boolean>;
  envSecrets: Record<string, boolean>;
  fieldFilter?: (field: ConfigFieldSchema) => boolean;
  onConfigChange: (key: string, value: unknown) => void;
  onSecretChange: (key: string, value: string) => void;
  onToggleClearSecret: (key: string) => void;
}

export function isProviderFieldVisible(
  field: ConfigFieldSchema,
  config: Record<string, unknown>,
  allFields: ConfigFieldSchema[]
): boolean {
  if (!field.visible_when) return true;
  return Object.entries(field.visible_when).every(([depKey, expected]) => {
    const raw = config[depKey];
    const fallback = allFields.find((f) => f.key === depKey)?.default;
    const effective =
      raw !== undefined && raw !== null && raw !== "" ? String(raw) : String(fallback ?? "");
    return Array.isArray(expected) ? expected.includes(effective) : effective === expected;
  });
}

export const DynamicProviderForm: React.FC<DynamicProviderFormProps> = ({
  provider,
  config,
  secrets,
  clearedSecrets,
  hasSecrets,
  envSecrets,
  fieldFilter,
  onConfigChange,
  onSecretChange,
  onToggleClearSecret,
}) => {
  const fields = provider.config_fields.filter((f) => {
    if (fieldFilter && !fieldFilter(f)) return false;
    return isProviderFieldVisible(f, config, provider.config_fields);
  });

  if (fields.length === 0) return null;

  return (
    <div className="space-y-2.5">
      {fields.map((field) => {
        if (field.field_type === "secret") {
          const saved = Boolean(hasSecrets[field.key]);
          const envSet = Boolean(envSecrets[field.key]);
          const cleared = Boolean(clearedSecrets[field.key]);
          const value = secrets[field.key] ?? "";
          return (
            <div key={field.key}>
              <div className="flex items-center justify-between mb-1">
                <label className="text-[11px] font-medium text-[#E6DFD3]">{field.label}</label>
                <div className="flex items-center gap-1.5 text-[10px]">
                  {saved && !cleared && (
                    <span className="px-1.5 py-0.5 rounded bg-[#0D3D38] text-[#2DD4BF] border border-[#1FB6A6]/40">
                      Saved
                    </span>
                  )}
                  {!saved && envSet && (
                    <span className="px-1.5 py-0.5 rounded bg-[#1E2228] text-[#A8A095] border border-[#3A3630]">
                      From env
                    </span>
                  )}
                  {saved && (
                    <button
                      type="button"
                      onClick={() => onToggleClearSecret(field.key)}
                      className={`px-1.5 py-0.5 rounded border transition-colors ${
                        cleared
                          ? "bg-[#3A1616] text-[#F6A6A1] border-[#E5534B]/40"
                          : "bg-[#1C1A17] text-[#A8A095] border-[#3A3630] hover:text-[#F4EFE6]"
                      }`}
                    >
                      {cleared ? "Will clear" : "Clear"}
                    </button>
                  )}
                </div>
              </div>
              <input
                type="password"
                autoComplete="new-password"
                value={value}
                disabled={cleared}
                onChange={(e) => onSecretChange(field.key, e.target.value)}
                placeholder={saved ? "•••••••• (leave blank to keep saved)" : field.placeholder ?? ""}
                className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6] disabled:opacity-50"
              />
              {field.hint && <p className="text-[10px] text-[#8E877D] mt-1">{field.hint}</p>}
            </div>
          );
        }

        if (field.field_type === "select") {
          const currentVal = String(config[field.key] ?? field.default ?? "");
          return (
            <div key={field.key}>
              <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                {field.label}
              </label>
              <select
                aria-label={field.label}
                value={currentVal}
                onChange={(e) => onConfigChange(field.key, e.target.value)}
                className="w-full px-2.5 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
              >
                {(field.options ?? []).map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
              {field.hint && <p className="text-[10px] text-[#8E877D] mt-1">{field.hint}</p>}
            </div>
          );
        }

        if (field.field_type === "string_list") {
          const rawVal = config[field.key];
          const textVal = Array.isArray(rawVal) ? rawVal.join(", ") : String(rawVal ?? "");
          return (
            <div key={field.key}>
              <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                {field.label}
              </label>
              <input
                type="text"
                value={textVal}
                onChange={(e) => onConfigChange(field.key, e.target.value)}
                placeholder={field.placeholder ?? ""}
                className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
              />
              {field.hint && <p className="text-[10px] text-[#8E877D] mt-1">{field.hint}</p>}
            </div>
          );
        }

        const strVal = String(config[field.key] ?? field.default ?? "");
        return (
          <div key={field.key}>
            <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
              {field.label}
            </label>
            <input
              type={field.field_type === "url" ? "url" : "text"}
              value={strVal}
              onChange={(e) => onConfigChange(field.key, e.target.value)}
              placeholder={field.placeholder ?? ""}
              className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
            />
            {field.hint && <p className="text-[10px] text-[#8E877D] mt-1">{field.hint}</p>}
          </div>
        );
      })}
    </div>
  );
};
