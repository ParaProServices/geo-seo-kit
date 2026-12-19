"""Wave 0 proof for passing an actual facade into extracted site checks."""

import importlib.util
import ipaddress
from pathlib import Path
from unittest.mock import patch

import pytest

SITE = (
    Path(__file__).resolve().parents[1]
    / "packages/geo-seo-site-verify/aeo_site_setup_verifier.py"
)


def _load(alias):
    spec = importlib.util.spec_from_file_location(alias, SITE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _probe_site(facade, url, host):
    return facade.get_once(url), facade.dns_report(host)


@pytest.mark.parametrize("alias", ["_gsk_site_verify", "playbook_site_verify"])
def test_site_facade_is_the_loaded_instance(alias):
    # Even identical spec names need independent dispatch without sys.modules.
    first, second = _load(alias), _load(alias)
    url, host = "https://example.com/", "example.com"
    with (
        patch.object(first, "get_once") as get,
        patch.object(first, "dns_report") as dns,
        patch.object(second, "get_once") as other_get,
        patch.object(second, "dns_report") as other_dns,
    ):
        assert _probe_site(first, url, host) == (get.return_value, dns.return_value)
        get.assert_called_once_with(url)
        dns.assert_called_once_with(host)
        other_get.assert_not_called()
        other_dns.assert_not_called()
        assert _probe_site(second, url, host) == (
            other_get.return_value,
            other_dns.return_value,
        )


def test_network_connection_is_late_bound():
    from parapro_aeo_mcp import network as net

    record = (2, 1, 6, "", ("93.184.216.34", 443))
    with (
        patch("socket.getaddrinfo", return_value=[record]),
        patch.object(
            net, "PinnedHTTPS", side_effect=RuntimeError("constructor reached")
        ) as connect,
    ):
        with pytest.raises(RuntimeError, match="constructor reached"):
            net.request(net.parse_url("https://example.com/"), 1024)
        connect.assert_called_once_with(
            "example.com", ipaddress.ip_address("93.184.216.34")
        )


def test_unregistered_verifiers_bind_real_dispatch_independently():
    first, second = _load("_gsk_site_verify"), _load("_gsk_site_verify")
    for module in (first, second):
        assert module.main.__self__ is module
        assert module.Site.facade is module
        assert module.get_once.__self__ is module
        assert module.verify_setup.__self__ is module
    with (
        patch.object(first, "skills_dir", return_value="first") as one,
        patch.object(second, "skills_dir", return_value="second") as two,
    ):
        assert first.main(["skills-dir"]) == 0
        one.assert_called_once_with()
        two.assert_not_called()
        assert second.main(["skills-dir"]) == 0
        two.assert_called_once_with()
