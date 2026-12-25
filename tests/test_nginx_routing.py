"""Regression tests preventing SPA / assets / backend Nginx routing mismatches."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_infra_nginx_routes_spa_and_assets_to_dashboard_not_control_plane():
    conf = (ROOT / "infra" / "nginx" / "nginx.conf").read_text(encoding="utf-8")

    # Root catch-all and /assets/ must proxy to tomato_dashboard, NEVER tomato_control_plane!
    assets_match = re.search(r"location\s+/assets/\s*\{([^}]*)\}", conf, re.DOTALL)
    assert assets_match is not None, "Missing explicit /assets/ location block"
    assert "proxy_pass http://tomato_dashboard;" in assets_match.group(1)

    root_match = re.search(r"location\s+/\s*\{([^}]*)\}", conf, re.DOTALL)
    assert root_match is not None, "Missing root / location block"
    assert "proxy_pass http://tomato_dashboard;" in root_match.group(1)
    assert "tomato_control_plane" not in root_match.group(1)

    # Backend APIs must remain mapped to their dedicated upstreams.
    for path, upstream in [
        (r"location\s+/v1/\s*\{([^}]*)\}", "tomato_gateway"),
        (r"location\s+/api/agent/\s*\{([^}]*)\}", "tomato_refund_agent"),
        (r"location\s+/api/\s*\{([^}]*)\}", "tomato_control_plane"),
        (r"location\s+=\s+/readyz\s*\{([^}]*)\}", "tomato_control_plane"),
    ]:
        m = re.search(path, conf, re.DOTALL)
        assert m is not None, f"Missing Nginx block matching {path}"
        assert f"proxy_pass http://{upstream};" in m.group(1)


def test_frontend_spa_nginx_and_vite_base_config():
    fe_conf = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "try_files $uri $uri/ /index.html;" in fe_conf
    assert "location /assets/" in fe_conf
    assert "try_files $uri =404;" in fe_conf

    vite_cfg = (ROOT / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert 'base: "/"' in vite_cfg
    assert 'base: "/dashboard/"' not in vite_cfg

    dockerfile = (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY nginx.conf /etc/nginx/conf.d/default.conf" in dockerfile
    assert "COPY --from=build /app/dist /usr/share/nginx/html" in dockerfile


def test_built_frontend_index_references_existing_assets_with_root_paths():
    dist = ROOT / "frontend" / "dist"
    index_html = dist / "index.html"
    if not index_html.exists():
        return
    html = index_html.read_text(encoding="utf-8")
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
    assert assets, "index.html should reference compiled /assets/ bundles"
    for rel in assets:
        asset_file = dist / rel.lstrip("/")
        assert asset_file.exists(), f"Referenced bundle missing from dist: {asset_file}"
