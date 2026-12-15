#!/usr/bin/env python3
"""Holt alle Einträge aus einer Zotero-Bibliothek und schreibt _data/bibliography.yml.

Umgebungsvariablen:
  ZOTERO_LIBRARY_ID    Nummer der Gruppe (aus der URL zotero.org/groups/<ID>/...) oder User-ID
  ZOTERO_LIBRARY_TYPE  "group" (Standard) oder "user"
  ZOTERO_API_KEY       API-Schlüssel mit Leserechten (bei privaten Bibliotheken nötig)
  OUTPUT_FILE          Zieldatei (Standard: _data/bibliography.yml)

Tags in Zotero:
  primary / secondary  ->  Feld "type"
  post:<slug>          ->  Feld "posts" (z. B. post:silliman-man-with-many-hats)
  alle anderen Tags    ->  Feld "tags"
Das Feld "Extra" wird als Notiz ("note") übernommen (HTML wie <em> ist erlaubt).
"""

import os
import re
import sys
import unicodedata

import requests
import yaml

TYPE_TAGS = {"primary", "secondary"}
POST_PREFIX = "post:"
SKIP_TYPES = {"attachment", "note", "annotation"}
KIND_MAP = {
    "book": "book",
    "bookSection": "chapter",
    "journalArticle": "article",
    "webpage": "web",
}
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


# ---------- Abruf ----------

def fetch_items(library_type, library_id, api_key):
    base = f"https://api.zotero.org/{library_type}s/{library_id}/items/top"
    headers = {"Zotero-API-Version": "3"}
    if api_key:
        headers["Zotero-API-Key"] = api_key
    items, start = [], 0
    while True:
        r = requests.get(
            base, headers=headers, timeout=30,
            params={"format": "json", "limit": 100, "start": start},
        )
        r.raise_for_status()
        page = r.json()
        if not page:
            break
        items.extend(page)
        start += len(page)
        if len(page) < 100:
            break
    return items


# ---------- Namen ----------

def split_name(c):
    if "name" in c:
        return c["name"].strip(), ""
    return c.get("lastName", "").strip(), c.get("firstName", "").strip()


def inverted(c):
    last, first = split_name(c)
    return f"{last}, {first}" if first else last


def natural(c):
    last, first = split_name(c)
    return f"{first} {last}".strip()


def join_authors(creators):
    """Erster Name 'Nachname, Vorname', weitere 'Vorname Nachname'."""
    if not creators:
        return ""
    names = [inverted(creators[0])] + [natural(c) for c in creators[1:]]
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + ", and " + names[-1]


def join_natural(creators):
    names = [natural(c) for c in creators]
    if len(names) <= 1:
        return "".join(names)
    if len(names) == 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + ", and " + names[-1]


# ---------- Einzelne Felder ----------

def parse_year(date):
    d = (date or "").strip()
    if not d:
        return ""
    if re.search(r"forthcoming|in press", d, re.I):
        return "forthcoming"
    m = re.search(r"\b(\d{4})\b", d)
    return m.group(1) if m else d


def fix_pages(pages):
    return re.sub(r"\s*[-\u2010\u2011\u2012\u2013\u2014]+\s*", "–", (pages or "").strip())


def fmt_access(s):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return (s or "").strip()
    y, mo, d = map(int, m.groups())
    return f"{MONTHS[mo - 1]} {d}, {y}"


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()


# ---------- Umwandlung ----------

def convert(item):
    d = item["data"]
    if d["itemType"] in SKIP_TYPES:
        return None

    creators = d.get("creators", [])
    authors = [c for c in creators if c.get("creatorType") == "author"]
    editors = [c for c in creators if c.get("creatorType") == "editor"]
    translators = [c for c in creators if c.get("creatorType") == "translator"]

    is_editor = False
    if not authors and editors and d["itemType"] == "book":
        authors, is_editor = editors, True

    kind = KIND_MAP.get(d["itemType"], "book")

    e = {"author": join_authors(authors)}
    if is_editor:
        e["is_editor"] = True
    e["year"] = parse_year(d.get("date"))
    e["title"] = d.get("title", "").strip()
    e["kind"] = kind

    def put(key, value):
        value = (value or "").strip()
        if value:
            e[key] = value

    if kind == "chapter":
        put("book", d.get("bookTitle"))
        put("editor", join_natural(editors))
        put("pages", fix_pages(d.get("pages")))
    elif kind == "article":
        put("journal", d.get("publicationTitle"))
        volume = (d.get("volume") or "").strip()
        issue = (d.get("issue") or "").strip()
        put("volume", f"{volume}.{issue}" if volume and issue else volume or issue)
        put("pages", fix_pages(d.get("pages")))
    elif kind == "web":
        put("url", d.get("url"))
        put("accessed", fmt_access(d.get("accessDate")))

    if kind in ("book", "chapter"):
        put("translator", join_natural(translators))
        put("place", d.get("place"))
        put("publisher", d.get("publisher"))

    extra = " ".join(l.strip() for l in (d.get("extra") or "").splitlines() if l.strip())
    put("note", extra)

    type_, tags, posts = None, [], []
    for t in d.get("tags", []):
        tag = t["tag"].strip()
        low = tag.lower()
        if low in TYPE_TAGS:
            type_ = type_ or low
        elif low.startswith(POST_PREFIX):
            posts.append(tag[len(POST_PREFIX):].strip())
        elif tag:
            tags.append(tag)
    e["type"] = type_
    e["tags"] = sorted(tags, key=norm)
    e["posts"] = sorted(posts)
    e["zotero_key"] = item["key"]

    for field in ("author", "year", "title"):
        if not e.get(field):
            print(f"WARNUNG: Eintrag {item['key']} ({e.get('title') or 'ohne Titel'}) "
                  f"hat kein Feld '{field}'.", file=sys.stderr)
    return e


def build_entries(items):
    entries = [e for e in (convert(i) for i in items) if e]

    def year_key(y):
        return int(y) if y.isdigit() else 9999

    entries.sort(key=lambda e: (
        norm(e["author"]),
        year_key(e["year"]),
        not e.get("is_editor", False),   # Herausgeberband vor Aufsatz (2002a, 2002b)
        norm(e["title"]),
    ))

    # a, b, c ... bei gleichem Autor und gleichem Jahr
    groups = {}
    for e in entries:
        if e["year"].isdigit():
            groups.setdefault((e["author"], e["year"]), []).append(e)
    for group in groups.values():
        if len(group) > 1:
            for i, e in enumerate(group):
                e["year"] = f"{e['year']}{chr(ord('a') + i)}"
    return entries


def main():
    library_id = os.environ.get("ZOTERO_LIBRARY_ID")
    if not library_id:
        sys.exit("ZOTERO_LIBRARY_ID ist nicht gesetzt.")
    library_type = os.environ.get("ZOTERO_LIBRARY_TYPE") or "group"
    api_key = os.environ.get("ZOTERO_API_KEY")
    output = os.environ.get("OUTPUT_FILE") or "_data/bibliography.yml"

    items = fetch_items(library_type, library_id, api_key)
    entries = build_entries(items)
    if not entries:
        sys.exit("Keine Einträge gefunden – Datei wird nicht überschrieben.")

    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write("# Automatisch aus Zotero erzeugt. Nicht von Hand bearbeiten,\n"
                "# Änderungen gehören in die Zotero-Bibliothek.\n\n")
        yaml.safe_dump(entries, f, allow_unicode=True, sort_keys=False,
                       default_flow_style=False, width=10000)
    print(f"{len(entries)} Einträge nach {output} geschrieben.")


if __name__ == "__main__":
    main()
