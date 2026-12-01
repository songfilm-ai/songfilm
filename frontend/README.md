# SongFilm Frontend (`songfilm-ui`)

React 18 + TypeScript + Vite + Tailwind CSS v4 studio frontend for SongFilm. Kept completely separate from the Python backend so the UI can be developed, tested, and deployed independently (or embedded via `<SongFilmStudio />` in a hosted shell).

For a full engineer-to-engineer walkthrough of the architecture and REST contract, see **[`docs/architecture-and-design.md`](../docs/architecture-and-design.md)**.

---

## Component Hierarchy & Data Flow

```mermaid
flowchart TD
    Main["main.tsx / index.ts"] --> App["App.tsx\nOwns: workspace, projects, activeProject, activeStep,\nshowAutopilotView, settingsOpen, coDirectorOpen, focusedShotId"]

    App --> Header["Header.tsx\nVideo/Mix Switcher, Dynamic Stepper,\nNew video, Ask the AI & Settings Buttons"]
    App --> Settings["SettingsModal.tsx\nStudio & Keys | Project | Advanced"]
    App -- "coDirectorOpen = true" --> CoDir["CoDirectorPanel.tsx\nLive Shot Monitor, Chat & Apply Fix Cards"]
    App -- "workspace = mix" --> MixStudio["mix/AudioMixStudio.tsx\n4-Step WeaveShift Wizard & History Modal"]

    App -- "workspace = video" --> StepRouter{"activeStep / Autopilot"}
    StepRouter -- "inputs / landing" --> DropStart["DropStartView.tsx\nProject Picker, Audio/Stems, AudioPolishPanel,\nMoodboardList & ExclusionsInput"]
    StepRouter -- "autopilot" --> Autopilot["AutopilotMonitor.tsx\nHands-Free Run Monitor & Take Control"]
    StepRouter -- "prompts" --> Blueprint["BlueprintView.tsx\nMusical Feel, Visual Bible, Cast/Sets,\nMentionTextarea, CoverageLintCard, CostComparisonCard"]
    StepRouter -- "cast" --> CastWorld["CastAndWorldView.tsx\nCharacter Sheets, BandPhotoModal,\nSet Plates, Hero Props & CoverageLintCard"]
    StepRouter -- "stills / videos" --> ReviewDesk["CinemaReviewDesk.tsx\nLiveGenerationBar, Opening-First Queue,\nQCBadges, OtherTakes & SFX Attach"]
    StepRouter -- "assemble" --> Assemble["StageAssemble.tsx\nRough Cut, Master Cinema Player, Timeline,\nOffline Final Render & ShortsGeneratorPanel"]

    DropStart & Blueprint & CastWorld & ReviewDesk & Assemble & CoDir --> ApiClient["api.ts\nTyped REST Client & projectFileUrl()"]
```

---

## Source Map

```text
frontend/
├── package.json
├── tsconfig.json
├── tsconfig.test.json               # Compiles src/lib for Node built-in test runner
├── .env.example                     # Configuration template (see docs/configuration.md)
├── vite.config.ts                   # Dev server port & /api/* proxy (SONGFILM_UI_PORT, SONGFILM_API_PROXY_TARGET)
├── index.html
├── tests/                           # Unit tests for pure helpers in src/lib/*.ts (`npm test`)
└── src/
    ├── main.tsx                     # React root mount
    ├── index.ts                     # Library exports for enterprise/hosted composition
    ├── studio.tsx                   # StudioProvider / StudioConfig slots, feature flags & live subscriptions
    ├── App.tsx                      # Workspace router, project state, Autopilot & Final Render polling
    ├── index.css                    # Tailwind v4 setup & dark studio scrollbar rules
    ├── vite-env.d.ts                # Typed import.meta.env (VITE_API_BASE_URL)
    ├── types.ts                     # TypeScript interfaces matching backend schemas & mvdirector Manifest
    ├── api.ts                       # Typed fetch client, configureApiClient() & projectFileUrl()
    ├── lib/                         # Pure, unit-tested domain helpers
    │   ├── apiConfig.ts             # Configurable baseUrl, headers, credentials & error hooks
    │   ├── markdown.ts              # Pure, XSS-safe Markdown AST parser (no innerHTML)
    │   ├── mergeDraft.ts            # Preserves unsaved edits when fresh ProjectDetail snapshots arrive
    │   ├── reviewQueue.ts           # Opening-hook-first shot review ordering
    │   ├── takes.ts                 # Multi-take selection helpers
    │   ├── costFormatting.ts        # USD pricing & first-pass vs expected cost formatting
    │   ├── audioCompare.ts          # Loudness-matched A/B audio compare helpers
    │   ├── continuityAssets.ts      # Continuity / reference / prop asset helpers
    │   ├── storyMentions.ts         # @-mention parsing for cast, sets & props
    │   ├── mixHelpers.ts            # WeaveShift profile suggestion, verdict tone & score explanations
    │   └── ...                      # exclusions, inputDraftSync, notifications, progressSummary, propHelpers, referenceTargets, renderSelection, studioFeatures, styleFields, wardrobePlan
    ├── hooks/
    │   ├── useSpeechDictation.ts    # Browser Web Speech API hook for microphone voice dictation
    │   ├── useAudioPlayback.ts      # Page-wide single-active <audio> player coordinator
    │   ├── useMixTracks.ts          # Audio Mix upload queue, reorder, sample loader & parity validation
    │   └── useMixJob.ts             # Audio Mix plan/review/preview/execute/cues state machine
    └── components/
        ├── Header.tsx               # Top studio bar, Video/Mix switcher, dynamic stage stepper, Settings & Co-Director buttons
        ├── SettingsModal.tsx        # 3-tab Studio & Keys, Project & Advanced settings + connection/wiring checks
        ├── CoDirectorPanel.tsx      # AI Co-Director drawer with live shot monitor & one-click prompt fix cards
        ├── DropStartView.tsx        # Stage 1 / Landing: project list, audio/stem drop, polish, moodboard & style
        ├── BlueprintView.tsx        # Stage 2: Musical Feel, Song Interpretation, Visual Bible, Cast/Sets & Shot Prompts
        ├── CastAndWorldView.tsx     # Stage 3: Character sheets, BandPhotoModal, Set Plates & Hero Props
        ├── CinemaReviewDesk.tsx     # Stage 4/5: Unified Stills & Video Clips review desk with LiveGenerationBar & OtherTakes
        ├── StageAssemble.tsx        # Stage 6: Rough Cut, Master Cut player, Offline Final Render, Shorts & Cleanup
        ├── AutopilotMonitor.tsx     # Hands-free end-to-end Autopilot monitor with Pause & Take Control
        ├── AudioPolishPanel.tsx     # Non-destructive EBU R128 mastering controls & PolishABCompare
        ├── ShortsGeneratorPanel.tsx # YouTube Shorts / Reels planner & renderer
        ├── CoverageLintCard.tsx     # Pre-spend asset coverage lint + 1-click Hero Prop creation
        ├── CostComparisonCard.tsx   # First-pass vs. rejection-adjusted expected cost & p90 card
        ├── QCBadges.tsx             # Reusable mvdirector QC score & check breakdown badges
        ├── SimpleMarkdown.tsx       # Renders lib/markdown.ts AST as React elements
        └── mix/                     # WeaveShift Audio Mix Studio (4-step wizard, previews, cue sheet, video bridge)
```

---

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `SONGFILM_UI_PORT` | `5173` | Dev server port |
| `SONGFILM_API_PROXY_TARGET` | `http://127.0.0.1:8000` | Where the dev server proxies `/api/*` |
| `VITE_API_BASE_URL` | *(empty: same origin)* | Backend origin baked into production builds when the API is hosted separately |

Copy [`.env.example`](.env.example) to `.env` to override these. See [`docs/configuration.md`](../docs/configuration.md) for details.

---

## Development & Build Commands

```bash
cd frontend

# Install dependencies
npm install

# Start the Vite dev server (http://localhost:5173 by default)
npm run dev

# Run strict TypeScript check
npm run typecheck

# Unit tests (compiles src/lib with tsc, then runs Node's built-in test runner)
npm test

# Build production bundle into dist/
npm run build
```
