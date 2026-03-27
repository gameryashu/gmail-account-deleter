import pytest
from gmail_scanner import _extract_domain

def test_extract_domain_standard():
    # Angle bracket format
    assert _extract_domain("GitHub <noreply@github.com>") == "github.com"
    
def test_extract_domain_bare():
    # Bare email without brackets
    assert _extract_domain("noreply@spotify.com") == "spotify.com"
    
def test_extract_domain_complex_name():
    # Name with quotes, spaces, special chars
    assert _extract_domain('"Spotify News | Weekly" <marketing@news.spotify.com>') == "news.spotify.com"
    
def test_extract_domain_utf8():
    # Encoded words in name
    assert _extract_domain("=?UTF-8?Q?Spotify?= <no-reply@spotify.com>") == "spotify.com"

def test_extract_domain_subdomain_plus_addressing():
    # Plus addressing and subdomains
    assert _extract_domain("Support <user.name+tag@sub.domain.co.uk>") == "sub.domain.co.uk"

def test_extract_domain_malformed_missing_bracket():
    # Missing closing bracket
    assert _extract_domain("No Reply <noreply@google.com") == "google.com"

def test_extract_domain_malformed_no_at():
    # Invalid email without @
    assert _extract_domain("Just A String") is None

def test_extract_domain_malformed_no_domain():
    # Missing domain part
    assert _extract_domain("User <user@>") is None

def test_extract_domain_case_insensitivity():
    # Uppercase domain in from header
    assert _extract_domain("Admin <admin@EXAMPLE.COM>") == "example.com"

def test_extract_domain_empty_string():
    # Empty string input
    assert _extract_domain("") is None
