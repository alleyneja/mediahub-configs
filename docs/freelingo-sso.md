# FreeLingo with Authentik sign-in (our build)

Upstream FreeLingo has no single sign-on, so r9 runs our own images: v1.19.0 plus OpenID Connect.
Source: `~/freelingo-fork` on i7, branch `authentik-sso`. Added 2026-12-31 (#127).

## Rebuild
    cd ~/freelingo-fork && git archive HEAD | ssh r9 'rm -rf ~/freelingo-build && mkdir ~/freelingo-build && tar -x -C ~/freelingo-build'
    # on r9, in ~/freelingo-build
    docker build -t freelingo-backend:sso-<ver> backend
    docker build -t freelingo-frontend:sso-<ver> -f frontend/Dockerfile .

## Upgrading upstream
Rebase the branch on the new tag. Upstream may add its own migration after 0067; ours (0068) then
needs its `down_revision` re-pointed, and a database already on 0068 needs care. Test on a copy first.

## Back to upstream images
The old code will not start against a database at revision 0068. First, with our image still running:
    docker exec freelingo-backend sh -c "cd /tmp && PYTHONPATH=/app alembic -c /app/alembic.ini downgrade -1"
Then restore the upstream image lines in the compose file. Pre-change dump:
`~/freelingo-backups/pre-sso-20261231.sql.gz` on r9.

## Settings to revisit
`OIDC_AUTO_REGISTER` is on: any Authentik user gets their own FreeLingo account on first sign-in.
The `admin` account keeps its dummy email and password on purpose (Jay, 2026-12-31); it is not linked.
`OIDC_LINK_BY_EMAIL` only matters for password accounts that share an Authentik email.
`ALLOW_REGISTRATION=false` (in r9's `.env`) since 2026-12-31: with open sign-up someone could register
another person's email first and be linked to their sign-in.

## History
- 2026-12-31: upstream declined the proposal for now (ArtCC/freelingo#500), so this build stays.
- 2026-12-31: rebased from v1.16.0 to v1.19.0 (only `.env.example` conflicted, no new migrations).
  Previous images `freelingo-{backend,frontend}:sso-1.16.0` are kept on r9: put that tag back to roll back.
  Database dump: `~/freelingo-backups/pre-1.19-20261231.sql.gz`.
