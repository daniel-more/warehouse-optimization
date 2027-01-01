# V0.6/V0.7 — Public HTTPS portfolio demonstration

For V0.7 strategy study and optional bounded guest execution, follow the [V0.7 upgrade guide](STRATEGY_STUDY.md). This original V0.6 documentation describes the read-only public configuration; guest execution is disabled by default.

This is an optional, single-host deployment for a synthetic portfolio. It is not
an enterprise multi-tenant production system. The public UI can browse reference
runs, inspect charts, and preview scenario JSON. It cannot run an optimization,
authenticate as operator, or read private experiment history. The existing CLI,
API, worker, private dashboard, and persistent job volume remain available.

## Architecture

```mermaid
flowchart LR
  Browser -->|HTTPS 443| Nginx
  Nginx -->|127.0.0.1:8502| PublicDashboard[Public Streamlit]
  PublicDashboard -->|Public-only bridge| Catalog[Reference-only FastAPI]
  Catalog --> Files[Read-only host showcase mount]
  Operator -->|SSH tunnel| PrivateDashboard[Private Streamlit :8501]
  PrivateDashboard -->|Private default network| API[Private FastAPI :8000]
  API --> DB[(Existing SQLite and result volume)]
  Worker --> DB
  Worker --> Solver[Pyomo / HiGHS]
```

The public containers have their own Docker bridge, no live-job storage mounts
(`warehouse-data` is never attached), and no private API credentials. When
enabled, `guest-api` uses its own isolated `guest-data` volume solely for
hashed invite codes (`invites.sqlite3`) on the internal `guest-demo` bridge.
The reference image (`Dockerfile.public`) contains only the catalog modules and
their lightweight dependencies—no optimizer, worker, or job API. Curated
synthetic benchmark folders are mounted read-only from the host
(`${WAREHOUSE_PUBLIC_REFERENCE_DIR:-./results}:/app/reference:ro`) and filtered
by `WAREHOUSE_PUBLIC_SHOWCASE_IDS` (default `dynamic_demo,dynamic_small,strategy_study`)
or an optional `showcase.json` file, so updating showcase benchmarks never
requires rebuilding container images. Only the public dashboard has a
host-published port, bound to loopback. The private API key remains essential;
Docker network separation is not equivalent to a cloud security boundary or a
sandbox against host compromise.

| Service | Host endpoint | Access |
|---|---|---|
| Nginx | public TCP 80 / 443 | ACME and redirect / HTTPS |
| Public dashboard | 127.0.0.1:8502 | Nginx only |
| Public catalog | none | public-demo Docker bridge |
| Private dashboard | 127.0.0.1:8501 | SSH tunnel, operator password |
| Private API | 127.0.0.1:8000 | SSH tunnel, API key |
| Worker | none | private Docker network, named volume |

The public services have 0.25/0.5 CPU ceilings and 384/768 MiB memory ceilings.
The original private limits remain unchanged. On a 2-vCPU, 12-GB ARM VM these
are limits, not reserved cores; CPU contention is possible. Keep one worker and
use the precomputed reference datasets for the public demo. Monitor actual use.

## 1. Upgrade the existing VM

First commit/merge the release into your own repository on your Mac, preserving
your private `.env`, untracked data, and local customizations. Pull that commit
into the existing VM repository (same Compose project and volume).
Do not copy a new `.env.example` over your existing `.env`.

```bash
# On the VM, in the existing repository root, after reviewing git status
git pull --ff-only
chmod -R a+rX results/
docker compose -f docker-compose.yml -f docker-compose.public.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.public.yml ps
```

Ensure host showcase directories are readable by container UID `10001`
(`chmod -R a+rX results/`). Subsequent showcase-only updates to `results/` take
effect immediately on `git pull` without rebuilding images (click **Refresh
data** in the dashboard). Keep the same Compose project name `warehouse-optimizer` and named volume
`warehouse-data`. Never use `down -v` during this upgrade. Do not use
`--remove-orphans` with the private-only Compose command. Avoid upgrading during
an active optimization job. Continue using the combined command for the
six-service deployment (`api`, `worker`, `dashboard`, `public-api`,
`public-dashboard`, `guest-api`).

Create or update `.env` locally if private operation is not already enabled:
set WAREHOUSE_API_KEY to a high-entropy secret and
WAREHOUSE_DASHBOARD_PASSWORD to a different strong password (at least 12
characters). Keep permissions restricted: `chmod 600 .env`. Never commit
the file. A blank API key intentionally allows unauthenticated local
development in the private API; **do not leave it blank on the VM**.
The public service always receives empty credentials independent of that file.

Verify on the VM:
```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8501/_stcore/health
curl -fsS http://127.0.0.1:8502/_stcore/health
docker compose -f docker-compose.yml -f docker-compose.public.yml port public-dashboard 8501
docker compose -f docker-compose.yml -f docker-compose.public.yml exec -T public-dashboard python -c 'import urllib.request; print(urllib.request.urlopen("http://public-api:8000/health").read().decode())'
# Private API should reject a request without a key:
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/v1/jobs
```
Expect public port `127.0.0.1:8502`, reference mode `public-reference`,
and private job HTTP 401. If ports differ, adjust both the Compose environment
and installer argument; never forward to the private UI.

To inspect the public UI from your Mac before opening internet ports:
```bash
ssh -N -L 8503:127.0.0.1:8502 oracle-vm
```
Browse http://localhost:8503. The existing private tunnel may continue to use
Mac port 8502 mapped to VM port 8501. Verify that the public UI has no operator
sign-in or experiment-history menu. Preview a configuration; no job is queued.

## 2. DNS and firewall

Use an A record pointing the chosen subdomain to the VM public IPv4 address.
Use a reserved public IP if available to prevent DNS drift. Do not change any
other records or nameservers. Replace the example hostname below with your
actual domain. Check from a machine outside the VM:
```bash
dig @8.8.8.8 +short A optimizer.example.com
dig @1.1.1.1 +short A optimizer.example.com
dig @8.8.8.8 +short AAAA optimizer.example.com
```
The A record must be the VM IPv4. An AAAA record should only exist if the VM
has a correctly configured public IPv6 listener and firewall. If DNS returns
NXDOMAIN, query the authoritative nameservers and wait for negative caches;
do not request a certificate until DNS works.

In OCI, check the VM VNIC's network security group and/or the subnet's
security list. Add stateful TCP ingress with source `0.0.0.0/0`, destination
ports 80 and 443, allowing all source ports, only for this public demo.
Keep SSH access on 22 restricted to authorized addresses where practical.
Do NOT open 8000, 8501, 8502, database or worker ports. Confirm no broader
rule inadvertently allows those ports. The instance also needs public IP,
internet gateway and outbound DNS/HTTPS for ACME.

Check the host firewall independently and retain your active SSH session:
```bash
sudo ss -lntp
sudo iptables -S INPUT
# If UFW is installed:
sudo ufw status verbose
```
If UFW manages the firewall and SSH is already allowed, allow TCP 80 and 443
using `sudo ufw allow 80/tcp` and `sudo ufw allow 443/tcp`.
On an iptables-managed VM with an established/related rule and an explicit
reject rule, add a targeted allow rule only if not already permitted:
```bash
sudo iptables -C INPUT -p tcp -m multiport --dports 80,443 -m conntrack --ctstate NEW -j ACCEPT ||
  sudo iptables -I INPUT 1 -p tcp -m multiport --dports 80,443 -m conntrack --ctstate NEW -j ACCEPT
```
Persist according to the existing firewall tooling, after checking rules
and connectivity; do not reset the firewall or activate a second manager blindly.
Docker's port publishing has its own firewall behavior, so loopback bindings
are intentional.

## 3. Install Nginx and issue HTTPS certificate

For the supported Ubuntu/Debian VM using distro packages:
```bash
sudo apt update
sudo apt install -y nginx certbot
# Confirm ports 80 and 443 aren't already in use by a different server.
sudo ss -lntp
sudo nginx -T
```
Review existing vhosts first. The installer is intended for one warehouse
demo per host. It creates a dedicated managed configuration under
`/etc/nginx/conf.d/warehouse-optimization.conf`, not changes to existing
virtual hosts. If another configuration already serves the same hostname,
resolve that manually before running.

```bash
sudo bash scripts/setup_https.sh optimizer.example.com you@example.com
```
Replace both placeholders. The script verifies the running public Compose
dashboard and reference backend, binds an HTTP-only ACME challenge site,
requests a webroot certificate using Certbot (agreeing to the CA terms), then
installs HTTPS reverse proxy configuration. If certificate issuance fails,
the bootstrap vhost remains HTTP 404 except for the challenge path. It does
not serve your app via plain HTTP. Fix DNS/reachability before retrying.
The optional third argument is the public dashboard loopback port (default 8502).
Never point the proxy at the private dashboard.

```bash
sudo nginx -t
sudo systemctl status nginx --no-pager
sudo certbot certificates
sudo systemctl list-timers --all | grep certbot
sudo certbot renew --dry-run
```
If distro Certbot's timer exists but is not active, enable it with
`sudo systemctl enable --now certbot.timer`. If installed via a different
package manager, use its documented renewal service. A deploy hook reloads
Nginx after successful renewal. Inspect an existing hook if one was retained.

Nginx forwards WebSocket upgrade headers for Streamlit. It redirects HTTP
to HTTPS, limits request and connection rates, rejects API paths, limits
HTTP request bodies, applies basic response headers and uses TLS 1.2/1.3.
The limits are intentionally conservative but do not meter messages inside
an upgraded WebSocket or prevent a distributed denial of service.
No aggressive Content-Security-Policy is imposed because it can break
Streamlit/Plotly. HSTS is initially one day for reversible rollout.
These controls are a starting point, not a security audit.

## 4. Acceptance checks from your Mac

```bash
bash scripts/check_public.sh optimizer.example.com
```
This uses normal certificate verification and checks the HTTP redirect,
health, GET and POST denial of job paths, and absence of Swagger.
In an incognito browser, verify all five public demo pages (`Overview`,
`Network allocation`, `Inventory dynamics`, `Solver diagnostics`, `Scenario
configuration`), charts, filters, download and preview configuration (plus
`Guest experiments` if named invite codes or `WAREHOUSE_GUEST_PASSWORD` are
configured). There should be no live-submit, operator-sign-in or
experiment-history option. A WebSocket connection should upgrade (101 in the
browser developer tools).
From a machine outside the VM, confirm 8000/8501/8502 cannot connect;
for example use `nc -vz -w 3 VM_PUBLIC_IP 8000` and repeat for 8501/8502.

Check private access still works using your existing local SSH alias:
```bash
# On Mac, not on VM
ssh -N -L 8502:127.0.0.1:8501 oracle-vm
```
Open http://localhost:8502 and sign in as operator. Submit the small
scenario, verify completion and prior job history. The live experiment
must never appear on the public UI.

## 5. Operations and rollback

```bash
docker stats --no-stream
docker compose -f docker-compose.yml -f docker-compose.public.yml logs --tail=80 public-api public-dashboard
sudo tail -n 50 /var/log/nginx/warehouse-error.log
```
Monitor disk, solver time and gaps, restarts, latency, certificate renewal,
and access-log growth. Keep base system and dependencies patched. Do not
place private inputs in the mounted showcase directories (`WAREHOUSE_PUBLIC_REFERENCE_DIR`).
Review demo artifacts before sharing; all supplied files are synthetic.

Stop public services without removing private services or the shared data:
```bash
docker compose -f docker-compose.yml -f docker-compose.public.yml stop public-dashboard public-api guest-api
sudo mv /etc/nginx/conf.d/warehouse-optimization.conf /etc/nginx/warehouse-optimization.disabled
sudo nginx -t && sudo systemctl reload nginx
```
This disables the managed vhost; other configured Nginx sites remain.
Close public ingress if no other service needs it. Preserve the certificate
and volume. Restore the file and restart public services to re-enable.
To roll back the optimizer/application code, use the previous Git commit
and build with the same project name; never delete the volume.

## Design decisions and limitations

The V0.3 model, generated datasets and reference results are unchanged.
No new live jobs run for public visitors. The public stack has no direct
database or private network attachment; it is still on the same physical host.
No HA, distributed queue, identity provider, external monitoring, WAF,
or Kubernetes are included. Those are potential next steps driven by
measured usage and business requirements, not prerequisites for a demo.

Official references:
- [OCI security lists](https://docs.oracle.com/en-us/iaas/Content/Network/Concepts/securitylists.htm)
- [Nginx WebSocket proxying](https://nginx.org/en/docs/http/websocket.html)
- [Nginx request limiting](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)
- [Nginx connection limiting](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html)
- [Certbot user guide](https://eff-certbot.readthedocs.io/en/stable/using.html)
