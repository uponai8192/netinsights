# apps/web

React frontend for the NetSapiens Migration Tool.

## Stack

- React 19 + TypeScript 6
- Vite 8
- Tailwind CSS v4 via the `@tailwindcss/vite` plugin (no `postcss.config.js` needed)
- TanStack Query (server state), React Router (routing), Zod (runtime validation)
- shadcn/ui as the future component library — base utilities
  (`class-variance-authority`, `clsx`, `tailwind-merge`, `lucide-react`) are
  preinstalled. Run `pnpm dlx shadcn@latest init` once UponAI design tokens are
  extracted into `docs/THEME.md`.

## First-time setup

```bash
pnpm install
cp .env.example .env.local
```

## Running

```bash
pnpm dev
```

Then visit http://localhost:5173. The dev server proxies `/api/*` to
`VITE_API_URL` (default `http://localhost:8000`), so in-app code calls `/api/health`
and never crosses a CORS boundary in development. In production, CloudFront does the
same job in front of the ALB.

## Scripts

```bash
pnpm dev          # vite dev server on :5173
pnpm build        # tsc -b && vite build
pnpm preview      # serve the production build locally
pnpm lint         # eslint
pnpm typecheck    # tsc --noEmit
pnpm format       # prettier --write .
pnpm format:check # prettier --check .
```
