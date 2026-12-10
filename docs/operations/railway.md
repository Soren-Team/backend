# Railway for the site

Railway hosts **only the site** since [ADR-0031](../adr/0031-backend-on-dokploy-and-site-on-railway.md).
The backend, with the API, the workers, the scheduler and RabbitMQ, runs on a Dokploy VPS
([dokploy.md](dokploy.md)), and the database is the Supabase project
([environments.md](environments.md)).

| Item | Value |
|---|---|
| Project | `Soren` (`2c362a3c-ef54-4677-a174-f15269ac9e91`), workspace ARQTEK |
| Repository | `Soren-Team/site` |
| What runs | the site: landing pages and the app at `/app` ([ADR-0023](../adr/0023-app-no-site.md)) |
| Domain | `soren.dev` (provisional) |

The service definition, with the build, the start command, the health route and the variable
names, lives in the site repository and in its own change. This page covers only what is
Railway's side.

## Variables

Two of them point somewhere else, and both matter on every deploy:

| Variable | Points to |
|---|---|
| `NEXT_PUBLIC_SUPABASE_URL` | the Supabase project URL |
| `SOREN_API_URL` | the API domain **on Dokploy**, not a Railway address |

`SOREN_API_URL` is the one that changed with the move: the site's server side calls the API on the
VPS. A variable left pointing to the old Railway service makes the app fail at the first request,
and the site shows the message instead of a page.

## Region

Railway has no region in South America. The site runs in the nearest one, and its server-side
calls to the API and to Supabase cross the continent. The browser goes straight to the API domain,
so only the rendered pages pay that distance.

## What is not here anymore

The nine backend services in the `development` environment, with the `rabbitmq-data` volume,
belong to the old Railway deployment. They still point at the old repository and their last
deploy failed. **They are not deleted by this change**: deleting needs the member's approval
([#130](https://github.com/Soren-Team/backend/issues/130)).
