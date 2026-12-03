import json
import os
import random
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

WEBHOOK_URL = (os.environ.get("DISCORD_WEBHOOK") or "").strip()
STATE_FILE = "product_state.json"

SEARCH_URLS = [
    {"url": "https://www.continente.pt/pesquisa/?q=pokemon+30+anos", "kind": "standard"},
    {"url": "https://www.continente.pt/pesquisa/?q=pokemon+30+anos+elite", "kind": "special"},
    {"url": "https://www.continente.pt/pesquisa/?q=pokemon+30+anos+ultra", "kind": "special"},
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Referer": "https://www.continente.pt/",
}


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"products": {}, "last_daily_check": ""}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def send_discord(content="", embed=None):
    if not WEBHOOK_URL:
        print("Error: DISCORD_WEBHOOK is not set.")
        return

    payload = {}
    if content:
        payload["content"] = content
    if embed:
        payload["embeds"] = [embed]

    response = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    if response.status_code not in (200, 204):
        print(f"Discord error: {response.status_code} - {response.text}")
    else:
        print("Discord notification sent successfully.")
    time.sleep(1)


def run_daily_check(state):
    now_lisbon = datetime.now(ZoneInfo("Europe/Lisbon"))
    today_str = now_lisbon.strftime("%Y-%m-%d")

    if (now_lisbon.hour == 0 and now_lisbon.minute >= 1) or now_lisbon.hour > 0:
        if state.get("last_daily_check") != today_str:
            embed = {
                "title": "✅ Daily Check - Continente Bot Active",
                "description": (
                    "The monitoring bot is running normally.\n"
                    f"Products currently tracked: **{len(state['products'])}**"
                ),
                "color": 3066993,
                "footer": {"text": f"Checked at {now_lisbon.strftime('%H:%M')} (Lisbon time)"},
            }
            send_discord(embed=embed)
            state["last_daily_check"] = today_str


def has_add_to_cart(tile):
    candidates = tile.select(
        "button, a, [role='button'], .add-to-cart, .js-add-to-cart, [data-action*='cart']"
    )

    for el in candidates:
        text = el.get_text(" ", strip=True).lower()
        aria_label = (el.get("aria-label") or "").lower()
        title_attr = (el.get("title") or "").lower()
        classes = " ".join(el.get("class") or []).lower()

        matches_label = (
            "adicionar ao carrinho" in text
            or "adicionar ao carrinho" in aria_label
            or "adicionar ao carrinho" in title_attr
            or "add to cart" in text
            or "add to cart" in aria_label
            or "add-to-cart" in classes
            or "js-add-to-cart" in classes
        )

        if not matches_label:
            continue

        is_disabled = (
            el.has_attr("disabled")
            or (el.get("aria-disabled") or "").lower() == "true"
            or "disabled" in classes
            or "d-none" in classes
            or "hidden" in classes
        )

        if not is_disabled:
            return True

    return False


def format_euro_price(raw_price):
    cleaned = re.sub(r"\s+", "", raw_price or "")
    match = re.search(r"(\d+)(?:[.,](\d{1,2}))?€?", cleaned)
    if not match:
        return None
    whole = match.group(1)
    decimals = match.group(2) if match.group(2) is not None else "00"
    return f"{whole},{decimals} €"


def parse_price_value(price_str):
    if not price_str or price_str == "N/A":
        return None
    match = re.search(r"(\d+)(?:[.,](\d{1,2}))?", price_str.replace(" ", ""))
    if not match:
        return None
    whole = match.group(1)
    decimals = (match.group(2) or "00").ljust(2, "0")
    try:
        return float(f"{whole}.{decimals}")
    except ValueError:
        return None


def extract_price(tile):
    decimal_el = tile.select_one("span.decimalPrice, .decimalPrice")
    decimal_text = decimal_el.get_text(" ", strip=True) if decimal_el else ""

    for attr in ("data-price", "content"):
        attr_el = tile.select_one(f"[{attr}]")
        if attr_el:
            val = (attr_el.get(attr) or "").strip()
            formatted = format_euro_price(val)
            if formatted:
                return formatted

    price_container = tile.select_one(
        ".ct-price-formatted, .pwc-tile--price, .price .sales .value, "
        ".price .value, .ct-price, [class*='price']"
    )
    if price_container:
        container_text = " ".join(price_container.get_text(" ", strip=True).split())
        if decimal_text and decimal_text not in container_text:
            container_text = f"{container_text} {decimal_text}"
        formatted = format_euro_price(container_text)
        if formatted:
            return formatted

    joined_text = " ".join(tile.stripped_strings)
    full_match = re.search(r"\d+(?:\s*,\s*\d{1,2})?\s*€", joined_text)
    if full_match:
        formatted = format_euro_price(full_match.group(0))
        if formatted:
            return formatted

    return "N/A"


def build_product_url(link_el):
    href = (link_el.get("href") or "").strip()
    if href.startswith(("http://", "https://")):
        return href
    if href:
        return f"https://www.continente.pt/{href.lstrip('/')}"
    return ""


def name_from_url(product_url):
    match = re.search(r"/produto/([^/?#]+?)(?:-\d+)?\.html", product_url)
    if not match:
        return ""
    slug = re.sub(r"-+", " ", match.group(1)).strip()
    return slug.title()


def extract_name(tile, link_el, product_url):
    selectors = [
        ".ct-tile--description a",
        "a.pwc-tile--description",
        ".pwc-tile--description",
        ".ct-tile--description",
        "[class*='product-name']",
        "[class*='tile--description']",
        "a[href*='/produto/']",
    ]

    for sel in selectors:
        for el in tile.select(sel):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text:
                return text

            for attr in ("aria-label", "title"):
                attr_val = " ".join((el.get(attr) or "").split())
                if attr_val:
                    return attr_val

    if link_el:
        for attr in ("aria-label", "title"):
            attr_val = " ".join((link_el.get(attr) or "").split())
            if attr_val:
                return attr_val

    img_el = tile.select_one("img")
    if img_el:
        alt_val = " ".join((img_el.get("alt") or "").split())
        if alt_val:
            return alt_val

    fallback = name_from_url(product_url)
    return fallback if fallback else "Continente Product"


def fetch_products(url, search_kind):
    found_products = {}
    try:
        response = requests.get(url, headers=HEADERS, timeout=20)
        if response.status_code == 429:
            print(f"[WARNING] Rate limit (429) hit on: {url}")
            return None
        response.raise_for_status()
    except Exception as exc:
        print(f"Failed to fetch {url}: {exc}")
        return None

    soup = BeautifulSoup(response.text, "html.parser")
    tiles = soup.select(".product-tile, [data-pid]")

    for tile in tiles:
        pid = tile.get("data-pid")
        if not pid:
            continue

        link_el = tile.select_one(
            ".ct-tile--description a, a.pwc-tile--description, a[href*='/produto/']"
        )
        if not link_el:
            continue

        product_url = build_product_url(link_el)
        name = extract_name(tile, link_el, product_url)
        price = extract_price(tile)

        img_el = tile.select_one("img.ct-tile-image, img")
        image_url = ""
        if img_el:
            image_url = (img_el.get("data-src") or img_el.get("src") or "").strip()

        available = has_add_to_cart(tile)

        name_lower = name.lower()
        is_special = (
            search_kind == "special"
            or "elite" in name_lower
            or "ultra" in name_lower
        )

        found_products[pid] = {
            "name": name,
            "price": price,
            "url": product_url,
            "image": image_url,
            "available": available,
            "special": is_special,
        }

    return found_products


def main():
    state = load_state()
    run_daily_check(state)

    previous_products = state.get("products", {})
    current_products = {}

    for item in SEARCH_URLS:
        result = fetch_products(item["url"], item["kind"])
        if result is not None:
            for pid, data in result.items():
                if pid in current_products:
                    data["special"] = data["special"] or current_products[pid]["special"]
                current_products[pid] = data

        time.sleep(random.uniform(2.5, 4.5))

    if not current_products and previous_products:
        print("No products returned (possible temporary block). Keeping previous state.")
        save_state(state)
        return

    alerts_sent = 0
    for pid, product in current_products.items():
        previous = previous_products.get(pid)
        alert_reason = None
        old_price_label = None

        current_val = parse_price_value(product["price"])
        previous_val = parse_price_value(previous.get("price")) if previous else None

        if previous is None and product["available"]:
            alert_reason = "🆕 NEW PRODUCT AVAILABLE!"
        elif (
            previous is not None
            and not previous.get("available", False)
            and product["available"]
        ):
            alert_reason = "🔄 BACK IN STOCK!"
        elif (
            previous is not None
            and product["available"]
            and current_val is not None
            and previous_val is not None
            and current_val < previous_val
        ):
            alert_reason = "📉 PRICE DROP!"
            old_price_label = previous.get("price", "N/A")

        if alert_reason:
            alerts_sent += 1
            is_new_product = alert_reason == "🆕 NEW PRODUCT AVAILABLE!"

            if product["special"]:
                title = f"🚨🚨 SPECIAL ALERT (ELITE / ULTRA) - {alert_reason}"
                color = 15548997
                mention = "@everyone 🔥 **SPECIAL PRODUCT DETECTED!**"
            else:
                title = f"⚡ {alert_reason}"
                color = 16766720
                mention = ""

            clean_name = (
                product["name"].replace("[", "").replace("]", "").strip()
                or name_from_url(product["url"])
                or "Continente Product"
            )
            product_url = (product["url"] or "").strip()
            has_valid_url = product_url.startswith(("http://", "https://"))

            # Link stays only on the item name for NEW PRODUCT AVAILABLE!
            description = (
                f"**[{clean_name}]({product_url})**"
                if has_valid_url
                else f"**{clean_name}**"
            )

            price_field_value = (
                f"~~{old_price_label}~~ → **{product['price']}**"
                if old_price_label
                else product["price"]
            )

            fields = [
                {"name": "Price", "value": price_field_value, "inline": True},
                {"name": "Status", "value": "Available Online", "inline": True},
            ]

            embed = {
                "title": title,
                "description": description,
                "color": color,
                "fields": fields,
                "footer": {"text": "Continente Online • Pokémon 30 Years"},
            }
            if has_valid_url and not is_new_product:
                embed["url"] = product_url
            if product["image"].startswith(("http://", "https://")):
                embed["thumbnail"] = {"url": product["image"]}

            send_discord(content=mention, embed=embed)

    print(f"Scan finished. Tracked: {len(current_products)} | Alerts sent: {alerts_sent}")

    for pid, product in current_products.items():
        previous_products[pid] = product

    state["products"] = previous_products
    save_state(state)


if __name__ == "__main__":
    main()
