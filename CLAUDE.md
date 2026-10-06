# semantic-map

Read first: `NEXT_STEPS.md` (current state and open work), `docs/project-scope.md` (design brief), then `docs/decisions.md` (later
decisions - these win where they differ), then the current plan in `docs/plans/`.

Working agreements:
- Log environment/setup hitches and a short entry per completed phase in `HITCHES.md`
  (newest first).
- Plan each larger phase in `docs/plans/` before building it; check open decisions with
  the user.
- Verify in the real app (running service, real files, a real MCP client) and report what
  was and wasn't verified.
- Commit only when asked.
- Prefer measured comparisons over assumptions for models and parameters.
- Use the project `.venv` (`python3 -m venv .venv`); there is no system pip/uv.
