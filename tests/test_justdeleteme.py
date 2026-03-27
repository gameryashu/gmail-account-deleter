import pytest
import justdeleteme

@pytest.fixture
def mock_sites(monkeypatch):
    # Mocking the network call to JustDeleteMe
    sites = [
        {
            "name": "Spotify",
            "url": "https://www.spotify.com/us/account/overview/",
            "difficulty": "medium",
            "domains": ["spotify.com"]
        },
        {
            "name": "GitHub",
            "url": "https://github.com/settings/admin",
            "difficulty": "easy"
        },
        {
            "name": "Netflix",
            "url": "https://www.netflix.com/CancelPlan",
            "difficulty": "hard",
            "domains": ["netflix.com", "nflx.com"]
        },
        {
            "name": "Amazon",
            "url": "https://amazon.com/privacy",
            "difficulty": "impossible",
            "domains": ["amazon.com", "amazon.in", "amazon.co.uk"]
        }
    ]
    monkeypatch.setattr(justdeleteme, "_load_sites", lambda: sites)


def test_normalise():
    assert justdeleteme._normalise("WWW.SPOTIFY.COM ") == "spotify.com"
    assert justdeleteme._normalise(" mail.github.com\n") == "mail.github.com"
    assert justdeleteme._normalise("www.www.example.com") == "www.example.com"


def test_match_domain_exact(mock_sites):
    # Exact match from domains list
    match = justdeleteme.match_domain("spotify.com")
    assert match is not None
    assert match["name"] == "Spotify"


def test_match_domain_fuzzy_subdomain(mock_sites):
    # Deeply nested subdomains should match against the root in the catalogue
    match = justdeleteme.match_domain("news.marketing.spotify.com")
    assert match is not None
    assert match["name"] == "Spotify"


def test_match_domain_derive_from_url(mock_sites):
    # GitHub has no "domains" field in our mock, so it derives from url: "github.com"
    match = justdeleteme.match_domain("reply.github.com")
    assert match is not None
    assert match["name"] == "GitHub"


def test_match_domain_multiple_domains(mock_sites):
    # Netflix has multiple listed domains
    match1 = justdeleteme.match_domain("mailer.nflx.com")
    assert match1 is not None
    assert match1["name"] == "Netflix"
    
    match2 = justdeleteme.match_domain("info.netflix.com")
    assert match2 is not None
    assert match2["name"] == "Netflix"


def test_match_domain_no_match(mock_sites):
    # Domain not in our mocked catalogue at all
    match = justdeleteme.match_domain("random-service.xyz")
    assert match is None


def test_service_domains_extraction():
    # Test that _service_domains produces URL hostnames, explicit domains, and slugs
    entry = {
        "name": "Cool App",
        "url": "https://www.cool-app.io/settings/delete",
        "domains": ["coolapp.com"]
    }
    fragments = justdeleteme._service_domains(entry)
    assert "coolapp.com" in fragments
    assert "cool-app.io" in fragments
    assert "coolapp" in fragments  # Slugified name
