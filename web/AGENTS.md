# web/AGENTS.md

## Commands (run from `web/`)

- Dev server: `npm run dev`
- Test suite: `npm test`
- Type check & build: `npm run build`
- Lint: `npm run lint`

## Conventions

- Stack: React 19, Vite, TypeScript (strict), Tailwind CSS.
- Keep page-level views in `web/src/pages/` and reusable UI/hooks cleanly separated.
- All live state updates (agent lifecycle, pending approvals, token analytics, handoffs) must consume the daemon's REST API and `/ws/events` WebSocket stream—do not mock or hardcode daemon state in production components.
- Whenever a backend payload in `server/contextos/api/` changes, update the corresponding TypeScript interfaces in `web/src/` in the same PR.
- Approval Gate UI must always display the requesting agent, exact command/action, target path/scope, and risk level before enabling Approve.
