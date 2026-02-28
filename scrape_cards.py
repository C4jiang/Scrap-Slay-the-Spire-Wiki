"""
Slay the Spire Card Scraper
Scrapes card tables from the Slay the Spire wiki and downloads card images.
"""

import os
import re
import time
import csv
import json
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

URLS = {
    "Ironclad":  "https://slay-the-spire.fandom.com/wiki/Ironclad_Cards",
    "Silent":    "https://slay-the-spire.fandom.com/wiki/Silent_Cards",
    "Defect":    "https://slay-the-spire.fandom.com/wiki/Defect_Cards",
    "Watcher":   "https://slay-the-spire.fandom.com/wiki/Watcher_Cards",
    "Colorless": "https://slay-the-spire.fandom.com/wiki/Colorless_Cards",
    "Status":    "https://slay-the-spire.fandom.com/wiki/Status",
    "Curse":     "https://slay-the-spire.fandom.com/wiki/Curse",
}

OUTPUT_DIR = Path("output")
IMAGE_DIR  = OUTPUT_DIR / "images"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

REQUEST_DELAY = 1          # seconds between HTTP requests (be polite)
IMAGE_DELAY   = 0.3        # seconds between image downloads

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def clean_text(text: str) -> str:
    """Collapse whitespace and strip surrounding spaces."""
    return re.sub(r"\s+", " ", text).strip()


def safe_filename(name: str, ext: str = "") -> str:
    """Turn a card name into a filesystem-safe filename."""
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    name = name.strip(". ")
    if ext and not name.endswith(ext):
        name += ext
    return name


def best_image_url(img_tag) -> str | None:
    """
    Extract the best-quality image URL from a wiki <img> tag.
    Fandom often uses `data-src` for lazy-loaded images and appends
    resize params.  We strip those to get the original.
    """
    url = img_tag.get("data-src") or img_tag.get("src")
    if not url:
        return None
    # Remove Fandom's resize / revision suffix for a cleaner image
    url = re.sub(r"/revision/.*", "", url)
    # Remove /scale-to-width-down/... suffix
    url = re.sub(r"/scale-to-width-down/\d+", "", url)
    return url


def download_image(url: str, dest: Path) -> bool:
    """Download an image if it hasn't been downloaded yet."""
    if dest.exists():
        return True
    try:
        resp = requests.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
        return True
    except Exception as exc:
        print(f"  [!] Failed to download {url}: {exc}")
        return False


# ---------------------------------------------------------------------------
# Scraping logic
# ---------------------------------------------------------------------------

def extract_keywords_from_cell(cell) -> list[dict]:
    """
    Extract keyword-tooltip spans from a table cell.
    Returns a list of {"name": ..., "url": ...} dicts.
    """
    keywords = []
    seen = set()
    for span in cell.find_all("span", class_="keyword-tooltip"):
        name = span.get("data-name", "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        link = span.find("a", href=True)
        href = link["href"] if link else ""
        if href and href.startswith("/"):
            href = "https://slay-the-spire.fandom.com" + href
        keywords.append({"name": name, "url": href})
    return keywords


def scrape_card_table(url: str, category: str) -> tuple[list[dict], dict[str, str]]:
    """
    Fetch one wiki page, locate the card table(s), and return:
      - a list of card dicts (with Keywords column)
      - a dict mapping keyword_name -> wiki_url (accumulated)
    """
    print(f"\n{'='*60}")
    print(f"Fetching: {category}  ({url})")
    print(f"{'='*60}")

    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # The card tables live inside the main content area
    content = soup.find("div", class_="mw-parser-output")
    if content is None:
        print("  [!] Could not find main content div.")
        return []

    tables = content.find_all("table", class_="wikitable")
    if not tables:
        # Fallback: try any table inside the content
        tables = content.find_all("table")
    if not tables:
        print("  [!] No tables found on the page.")
        return []

    # Detect if this is a simple page (Status/Curse) with fewer columns
    is_simple = category in ("Status", "Curse")

    cards: list[dict] = []
    keyword_map: dict[str, str] = {}  # keyword name -> wiki URL

    for table in tables:
        rows = table.find_all("tr")
        for row in rows:
            cells = row.find_all(["td", "th"])
            if not cells:
                continue

            # Skip header rows (all <th>)
            if all(c.name == "th" for c in cells):
                continue

            # We'll grab text from each cell and also look for an <img>.
            texts = [clean_text(c.get_text()) for c in cells]

            # Find the image in the row
            img_tag = row.find("img")
            img_url = best_image_url(img_tag) if img_tag else None

            # Extract keywords from the last cell (Description)
            desc_cell = cells[-1]
            row_keywords = extract_keywords_from_cell(desc_cell)

            # Filter out empty-string cells (spacer <td> with only an image)
            non_empty = [t for t in texts if t]

            if not non_empty:
                continue

            # ── Status / Curse pages ──
            # These tables have: Name | Picture | Description | (optional Note)
            # So non_empty is typically [Name, Description] or
            # [Name, Description, Note]
            if is_simple:
                if len(non_empty) >= 1:
                    name        = non_empty[0]
                    rarity      = ""
                    card_type   = category        # "Status" or "Curse"
                    energy      = ""
                    # The wiki may include a Type cell ("Status"/"Curse");
                    # skip it if present so it doesn't leak into the description.
                    rest = non_empty[1:]
                    if rest and rest[0].lower() in ("status", "curse"):
                        rest = rest[1:]
                    description = " ".join(rest)
                else:
                    continue
            # ── Standard card pages (Ironclad, Silent, Defect, Watcher, Colorless) ──
            # Columns: Name | Picture | Rarity | Type | Energy | Description
            # After filtering empties: [Name, Rarity, Type, Energy, Description]
            elif len(non_empty) >= 5:
                name        = non_empty[0]
                rarity      = non_empty[1]
                card_type   = non_empty[2]
                energy      = non_empty[3]
                description = " ".join(non_empty[4:])
            elif len(non_empty) == 4:
                name        = non_empty[0]
                rarity      = non_empty[1]
                card_type   = non_empty[2]
                energy      = ""
                description = non_empty[3]
            elif len(non_empty) == 3:
                name        = non_empty[0]
                rarity      = ""
                card_type   = non_empty[1]
                energy      = ""
                description = non_empty[2]
            else:
                continue  # not enough data

            # Determine local image path
            pic_local = ""
            if img_url:
                ext = Path(urlparse(img_url).path).suffix or ".png"
                # Keep only common image extensions
                if ext.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
                    ext = ".png"
                pic_filename = safe_filename(f"{category}_{name}", ext)
                pic_local = str(IMAGE_DIR / pic_filename)
            else:
                pic_filename = ""

            # Accumulate keywords
            kw_names = []
            for kw in row_keywords:
                kw_names.append(kw["name"])
                if kw["name"] not in keyword_map and kw["url"]:
                    keyword_map[kw["name"]] = kw["url"]

            card = {
                "Category":      category,
                "Name":          name,
                "Picture_URL":   img_url or "",
                "Picture_Local": pic_local,
                "Rarity":        rarity,
                "Type":          card_type,
                "Energy":        energy,
                "Description":   description,
                "Keywords":      ", ".join(kw_names),
            }
            cards.append(card)
            kw_str = f" [{', '.join(kw_names)}]" if kw_names else ""
            print(f"  + {name:30s} | {rarity:12s} | {card_type:8s} | {energy:3s} | {description[:40]}{kw_str}")

    print(f"  => {len(cards)} cards found for {category}")
    return cards, keyword_map


# ---------------------------------------------------------------------------
# Keyword scraping
# ---------------------------------------------------------------------------

def scrape_keyword_definitions(keyword_map: dict[str, str]) -> list[dict]:
    """
    For each keyword, fetch its wiki page and extract the first paragraph
    as a short description/definition.
    Returns a sorted list of {Keyword, URL, Description} dicts.
    """
    results: list[dict] = []
    for name in sorted(keyword_map):
        url = keyword_map[name]
        print(f"  Keyword: {name:25s} ... ", end="", flush=True)
        desc = ""
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            content = soup.find("div", class_="mw-parser-output")
            if content:
                # Grab the first <p> that has real text
                for p in content.find_all("p", recursive=False):
                    text = clean_text(p.get_text())
                    if text and len(text) > 10:
                        desc = text
                        break
        except Exception as exc:
            desc = f"[Error: {exc}]"
        print(desc[:70] if desc else "(no description)")
        results.append({
            "Keyword":     name,
            "URL":         url,
            "Description": desc,
        })
        time.sleep(IMAGE_DELAY)
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)

    all_cards: list[dict] = []
    all_keywords: dict[str, str] = {}  # name -> wiki URL

    # 1. Scrape all card pages
    for category, url in URLS.items():
        cards, kw_map = scrape_card_table(url, category)
        all_cards.extend(cards)
        all_keywords.update(kw_map)
        time.sleep(REQUEST_DELAY)

    if not all_cards:
        print("\nNo cards scraped. Exiting.")
        return

    # 2. Save cards to CSV
    csv_path = OUTPUT_DIR / "slay_the_spire_cards.csv"
    fieldnames = ["Category", "Name", "Picture_URL", "Picture_Local",
                  "Rarity", "Type", "Energy", "Description", "Keywords"]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_cards)
    print(f"\n[CSV] Saved {len(all_cards)} cards to {csv_path}")

    # 3. Save cards to JSON
    json_path = OUTPUT_DIR / "slay_the_spire_cards.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(all_cards, f, indent=2, ensure_ascii=False)
    print(f"[JSON] Saved {len(all_cards)} cards to {json_path}")

    # 4. Scrape keyword definitions
    print(f"\n{'='*60}")
    print(f"Scraping {len(all_keywords)} keyword definitions...")
    print(f"{'='*60}")
    keyword_data = scrape_keyword_definitions(all_keywords)

    # 5. Save keywords to CSV
    kw_csv_path = OUTPUT_DIR / "keywords.csv"
    kw_fields = ["Keyword", "URL", "Description"]
    with open(kw_csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=kw_fields)
        writer.writeheader()
        writer.writerows(keyword_data)
    print(f"\n[CSV] Saved {len(keyword_data)} keywords to {kw_csv_path}")

    # 6. Save keywords to JSON
    kw_json_path = OUTPUT_DIR / "keywords.json"
    with open(kw_json_path, "w", encoding="utf-8") as f:
        json.dump(keyword_data, f, indent=2, ensure_ascii=False)
    print(f"[JSON] Saved {len(keyword_data)} keywords to {kw_json_path}")

    # 7. Download card images
    print(f"\nDownloading images to {IMAGE_DIR} ...")
    downloaded, skipped, failed = 0, 0, 0
    for card in all_cards:
        url = card["Picture_URL"]
        local = card["Picture_Local"]
        if not url or not local:
            skipped += 1
            continue
        dest = Path(local)
        if dest.exists():
            skipped += 1
            continue
        ok = download_image(url, dest)
        if ok:
            downloaded += 1
        else:
            failed += 1
        time.sleep(IMAGE_DELAY)

    print(f"\n[Images] Downloaded: {downloaded}  |  Skipped (exists): {skipped}  |  Failed: {failed}")
    print("\nDone!")


if __name__ == "__main__":
    main()
