---
trigger: always_on
description: Enforce a model-agnostic core with isolated BYOK provider adapters and schema-driven UI.
---

# Model-Agnostic Core + Isolated BYOK Adapters

This is an open-source project. The core application must remain strictly vendor- and model-agnostic, while allowing users to connect their own providers via isolated BYOK (Bring Your Own Key/License) adapters.

## 1. Core Code (Everything outside `adapters/` or `plugins/`)
- **Prohibited:**
  - Do NOT import vendor SDKs (e.g., `openai`, `anthropic`, `google-genai`, `replicate`, `fal`, etc.).
  - Do NOT reference specific models, weights, or vendors (e.g., LTX, Wan, Flux, Claude, ChatGPT, Gemini, Kling) in code, types, config defaults, or comments.
  - Do NOT add model-specific parameters, prompt templates, or API quirks to core logic.
- **Allowed:**
  - Define generic, capability-based interfaces and plugin contracts (e.g., `LLMProvider`, `ImageEditorPlugin`, `VideoGenerationBackend`) and a provider registry.
  - Implement generic protocol-level clients (e.g., standard HTTP/REST or OpenAI-compatible wire format) where `base_url`, `api_key`, and `model` are supplied entirely by the user at runtime.
  - Write mock or stub providers for tests using generic names (e.g., `MockLLMProvider`, `MockVideoProvider`).

## 2. Optional BYOK Adapters (`adapters/` or `plugins/` only)
- Vendor-specific SDK imports and integrations are permitted **only** inside this directory.
- Every adapter MUST implement a generic core interface.
- Every adapter MUST require the user to supply their own API key, credentials, or license at runtime—never hardcode keys, hosted endpoints, or proprietary commercial defaults.
- Each adapter MUST expose a metadata schema (e.g., `id`, `displayName`, and `configFields` with types like `secret`, `text`, `url`) so the UI can configure it dynamically.
- Vendor SDKs MUST be declared as optional dependencies (e.g., optional extras in `pyproject.toml` or optional peer dependencies in `package.json`), never required by the core package.

## 3. UI & Configuration Layer
- Do NOT hardcode vendor names, logos, model dropdowns, or provider-specific forms (e.g., "Claude Settings", "OpenAI Key") into UI components.
- Render provider and BYOK settings dynamically from registered adapter metadata schemas or a generic endpoint configuration form (`displayName`, `baseUrl`, `apiKey`, `model`).
- Store, pass, and mask user-supplied credentials generically (keyed by `providerId`), never as vendor-named state variables (e.g., `anthropicApiKey`).

## 4. Enforcement & Commercial Boundary
- If a feature requires proprietary, hosted, or model-specific behavior that does not fit a generic BYOK adapter, expose a clean hook or interface in this OSS repo so the commercial layer can implement it externally without modifying OSS internals.
