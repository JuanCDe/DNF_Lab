"""Public image search and video sources for DNF Lab."""
import json
import os
import re
import subprocess
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError

# Public application identifier used by the CMAS TV web player.
CMAS_APPLICATION_ID = "cmastv-webapp-u5s6hJjcn78ex0kM"
CMAS_LOGIN_REQUIRED = "Sign in to CMAS TV in DNF Lab to watch this replay."


def cmas_login(email, password):
    if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
        raise ValueError("Enter your CMAS TV email and password.")
    request = Request(
        "https://service-platform.sportall.tv/auth/signin",
        data=json.dumps({"email": email.strip(), "password": password}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "X-Application-Id": os.environ.get("DNF_CMAS_APPLICATION_ID", "").strip() or CMAS_APPLICATION_ID},
    )
    try:
        with urlopen(request, timeout=12) as response:
            result = json.load(response)
    except HTTPError as error:
        if error.code in (400, 401, 403):
            raise ValueError("CMAS TV could not sign you in. Check your email and password.") from None
        raise
    if not isinstance(result.get("token"), str) or not result["token"]:
        raise ValueError("CMAS TV could not sign you in. Try again on CMAS TV.")
    return {"token": result["token"]}

BRAVE_THUMBNAILS = "imgs.search.brave.com"
BROWSER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
BRAVE_ORIGINAL = re.compile(
    r'thumbnail:\{src:("(?:\\.|[^"\\])*")[^{}]{0,600}?original:("(?:\\.|[^"\\])*")'
)


def public_url(value):
    parsed = urlsplit(value)
    return (parsed.scheme in ("http", "https") and parsed.hostname
            and not parsed.username and not parsed.password)


class BraveImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = {}

    def handle_starttag(self, tag, attrs):
        if tag != "img":
            return
        attrs = dict(attrs)
        rank = attrs.get("data-rank", "")
        src = attrs.get("src", "")
        if rank.isdecimal() and int(rank) < 10 and urlsplit(src).hostname == BRAVE_THUMBNAILS:
            self.images.setdefault(int(rank), {"thumbnail": src, "title": attrs.get("alt", "")})


def search_photos(name):
    name = name.strip()
    if not name or len(name) > 120:
        raise ValueError("Enter an athlete name.")
    query = name + " freediving"
    key = os.environ.get("DNF_BRAVE_API_KEY")
    if key:
        request = Request("https://api.search.brave.com/res/v1/images/search?" +
                          urlencode({"q": query, "count": 10, "safesearch": "strict"}),
                          headers={"X-Subscription-Token": key, "Accept": "application/json"})
        with urlopen(request, timeout=12) as response:
            result = json.load(response)
        images = [
            {"thumbnail": item["thumbnail"]["src"], "title": item.get("title", ""),
             "original": item.get("properties", {}).get("url", "")}
            for item in result.get("results", [])[:10]
            if public_url(item.get("thumbnail", {}).get("src", ""))
        ]
    else:
        url = "https://search.brave.com/images?" + urlencode({"q": query.lower()})
        try:
            response = subprocess.run(
                ["curl", "-q", "--fail", "--silent", "--location", "--max-time", "12",
                 "--max-filesize", "3000000", "--proto", "=https", "--proto-redir", "=https",
                 "--user-agent", BROWSER_AGENT, url],
                capture_output=True, check=True, timeout=14,
            )
        except subprocess.SubprocessError as error:
            raise OSError("Public image results unavailable") from error
        html = response.stdout.decode("utf-8", errors="replace")
        parser = BraveImages()
        parser.feed(html)
        images = [value for _, value in sorted(parser.images.items())]
        if not images and "data-rank=" not in html:
            raise OSError("Public image results unavailable")
        originals = {json.loads(match[1]): json.loads(match[2]) for match in BRAVE_ORIGINAL.finditer(html)}
        for image in images:
            original = originals.get(image["thumbnail"], "")
            if public_url(original):
                image["original"] = original
    return {"query": query, "images": images}


def sportall(query, variables, application_id="", token=""):
    request = Request(
        "https://service-platform.sportall.tv/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "X-Application-Id": application_id,
                 **({"Authorization": "Bearer " + token} if token else {})},
    )
    with urlopen(request, timeout=12) as response:
        result = json.load(response)
    if result.get("errors"):
        if any((error.get("extensions") or {}).get("statusCode") in (401, 403)
               for error in result["errors"]):
            raise ValueError(CMAS_LOGIN_REQUIRED)
        raise ValueError("CMAS TV could not complete this request. Try again later.")
    return result.get("data") or {}


def video_sessions(value):
    if len(value) > 2000 or not public_url(value):
        raise ValueError("Enter a valid CMAS TV competition URL.")
    parsed = urlsplit(value)
    match = re.fullmatch(r"/sportitemset/([0-9a-fA-F]{24})/?", parsed.path)
    if parsed.hostname != "tv.cmas.org" or not match:
        raise ValueError("Enter a CMAS TV competition link containing /sportitemset/.")
    competition = sportall("""
        query DnfSessions($id: ID!) {
          sportItemSet(id: $id) {
            title items { id title subtitle }
          }
        }
    """, {"id": match[1]}).get("sportItemSet")
    if not competition:
        raise ValueError("CMAS TV could not find this competition.")
    sessions = [
        {"url": "https://tv.cmas.org/sportitem/" + item["id"],
         "title": item.get("title") or "Untitled session",
         "subtitle": item.get("subtitle") or ""}
        for item in competition.get("items") or []
        if re.fullmatch(r"[0-9a-fA-F]{24}", item.get("id", ""))
    ]
    if not sessions:
        raise ValueError("This CMAS TV competition has no sessions available yet.")
    return {"title": competition.get("title") or "CMAS TV", "sessions": sessions}


def online_video(value, token=""):
    if len(value) > 2000 or not public_url(value):
        raise ValueError("Enter a valid video URL.")
    parsed = urlsplit(value)
    if parsed.hostname != "tv.cmas.org":
        raise ValueError("Use a CMAS TV replay or a direct MP4, WebM or HLS link.")
    match = re.fullmatch(r"/sportitem/([0-9a-fA-F]{24})/?", parsed.path)
    if not match:
        raise ValueError(
            "This CMAS TV link opens a page or collection. Open it on CMAS TV, "
            "choose a competition and a specific replay session, then copy that "
            "session’s link containing /sportitem/ into DNF Lab."
        )
    application_id = os.environ.get("DNF_CMAS_APPLICATION_ID", "").strip() or CMAS_APPLICATION_ID
    item_id = match[1]
    item = sportall("""
        query DnfVideo($id: ID!) {
          sportItem(id: $id) {
            title premiumLocked legal { blocked } lockedByUserLocation
            accessRequiresUserAuthentication mediaToRead { id title }
          }
        }
    """, {"id": item_id}, application_id, token).get("sportItem")
    if not item:
        raise ValueError("CMAS TV could not find this replay.")
    if item.get("accessRequiresUserAuthentication") and not token:
        raise ValueError(CMAS_LOGIN_REQUIRED)
    if item.get("premiumLocked"):
        raise ValueError("Your CMAS TV account needs access to this replay. Check your subscription on CMAS TV.")
    if (item.get("legal") or {}).get("blocked") or item.get("lockedByUserLocation"):
        raise ValueError("CMAS TV restricts playback of this replay in your location.")
    media = item.get("mediaToRead")
    if not media:
        raise ValueError("CMAS TV has no playable media for this replay.")
    playback = sportall("""
        mutation DnfPlayback($input: GenerateSportItemMediaPlaybackUrlInput!) {
          generateSportItemMediaPlaybackUrl(input: $input) { url access }
        }
    """, {"input": {"sportItemId": item_id, "mediaId": media["id"]}}, application_id, token)
    result = playback.get("generateSportItemMediaPlaybackUrl") or {}
    source = result.get("url") or ""
    if result.get("access") != "Granted" or not public_url(source):
        raise ValueError("CMAS TV did not grant playback for this replay.")
    return {"source": source, "title": item.get("title") or media.get("title") or "CMAS TV"}
