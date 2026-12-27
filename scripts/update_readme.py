#!/usr/bin/env python3
"""
Update README.md module table using Drupal.org release history.

Outputs:
- Latest release (supported branch, then stable, then Drupal 12 capable)
- Composer install constraint (major/minor, with @alpha/@beta/@RC if needed)
- Works with Drupal (from latest release used for display)
- Notes listing modules without Drupal 11 or 12 compatible releases
"""

from __future__ import annotations

import argparse
import html
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path


README_PATH = Path("README.md")
TABLE_RE = re.compile(r"<table width=\"100%\">.*?</table>", re.S)


def fetch_release_history(module_name: str, retries: int = 3) -> bytes:
    url = f"https://updates.drupal.org/release-history/{module_name}/current"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "drupal-modules-readme-updater/1.0 (+https://github.com/)"
        },
    )
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=20) as resp:
                return resp.read()
        except Exception as err:  # pragma: no cover - best-effort network IO
            last_err = err
            if attempt < retries - 1:
                time.sleep(1 + attempt)
    raise last_err


def is_dev(version: str) -> bool:
    lowered = version.lower()
    return "-dev" in lowered or lowered.endswith(".x-dev") or lowered.endswith("x-dev")


def major_minor(version: str) -> str:
    parts = version.split(".")
    if len(parts) >= 2:
        return ".".join(parts[:2])
    return version


def core_compat_supports_major(core_compat: str, major: int) -> bool:
    """Return whether a Drupal core compatibility string allows a major version."""
    for part in re.split(r"\s*\|\|?\s*", core_compat.strip()):
        bounds = re.findall(r"(>=|<=|>|<)\s*(\d+)((?:\.\d+)*)", part)
        if bounds:
            allowed = True
            for operator, number, rest in bounds:
                bound = int(number)
                if operator.startswith(">"):
                    allowed = allowed and major >= bound
                elif operator == "<" and not rest.strip(".0"):
                    allowed = allowed and major < bound
                else:
                    allowed = allowed and major <= bound
            if allowed:
                return True
        else:
            match = re.match(r"[\^~=v]*\s*(\d+)", part)
            if match and int(match.group(1)) == major:
                return True

    return False


def is_modern_core_compat(core_compat: str) -> bool:
    return any(
        core_compat_supports_major(core_compat, major) for major in (9, 10, 11, 12)
    )


def is_prerelease(version: str) -> bool:
    return bool(re.search(r"-(alpha|beta|rc)\d*$", version, re.I))


def version_key(version: str) -> tuple[int, ...]:
    """Sort key for release numbers, including pre-releases and 8.x- versions."""
    base = re.sub(r"^\d+\.x-", "", version)
    number, _, qualifier = base.partition("-")
    stages = {"alpha": 0, "beta": 1, "rc": 2}
    match = re.match(r"(alpha|beta|rc)(\d*)", qualifier.lower())
    stage = (stages[match.group(1)], int(match.group(2) or 0)) if match else (3, 0)
    parts = [int(p) for p in re.findall(r"\d+", number)]
    return tuple((parts + [0, 0, 0])[:3]) + stage


def choose_release(releases: list[dict], supported: list[str]) -> dict | None:
    """Pick a supported, stable, Drupal 12 capable release, in that order."""

    def works_with(release: dict, major: int) -> bool:
        return core_compat_supports_major(release["core_compat"], major)

    candidates = (
        [r for r in releases if works_with(r, 11) or works_with(r, 12)]
        or [r for r in releases if is_modern_core_compat(r["core_compat"])]
        or releases
    )
    return max(
        candidates,
        key=lambda r: (
            r["version"].startswith(tuple(supported)),
            not is_prerelease(r["version"]),
            works_with(r, 12),
            version_key(r["version"]),
        ),
        default=None,
    )


def composer_constraint(version: str) -> str:
    match = re.match(r"^\d+\.x-(.+)$", version)
    if match:
        version = match.group(1)

    base = version
    qualifier = ""
    if "-" in version:
        base, qualifier = version.split("-", 1)

    base = major_minor(base)
    constraint = f"^{base}"

    if qualifier:
        q = qualifier.lower()
        if q.startswith("alpha"):
            constraint += "@alpha"
        elif q.startswith("beta"):
            constraint += "@beta"
        elif q.startswith("rc"):
            constraint += "@RC"

    return constraint


def parse_table(table_html: str) -> list[dict[str, str]]:
    rows = re.findall(r"<tr>.*?</tr>", table_html, flags=re.S)
    if not rows:
        raise ValueError("No table rows found")

    body_rows = rows[1:]
    parsed = []
    for row in body_rows:
        cols = re.findall(r"<td>(.*?)</td>", row, flags=re.S)
        if len(cols) != 6:
            raise ValueError(f"Unexpected column count: {len(cols)}")

        name = html.unescape(re.sub(r"\s+", " ", cols[0]).strip())
        latest = html.unescape(re.sub(r"\s+", " ", cols[1]).strip())
        desc = html.unescape(re.sub(r"\s+", " ", cols[2]).strip())

        link_match = re.search(r'href=\"([^\"]+)\"', cols[3])
        url = link_match.group(1) if link_match else re.sub(r"\s+", " ", cols[3]).strip()
        url = html.unescape(url)

        composer_text = html.unescape(re.sub(r"<code>|</code>", "", cols[4]).strip())
        works = html.unescape(re.sub(r"\s+", " ", cols[5]).strip())

        parsed.append(
            {
                "name": name,
                "latest": latest,
                "desc": desc,
                "url": url,
                "composer": composer_text,
                "works": works,
            }
        )

    return parsed


def cell(value: str) -> str:
    return html.escape(value, quote=False)


def build_table(rows: list[dict[str, str]]) -> str:
    header_html = (
        "<table width=\"100%\">\n"
        "  <thead>\n"
        "    <tr>\n"
        "      <th>projectname</th>\n"
        "      <th>Latest release</th>\n"
        "      <th>Description</th>\n"
        "      <th>Projectpage</th>\n"
        "      <th>composer install</th>\n"
        "      <th>Works with Drupal</th>\n"
        "    </tr>\n"
        "  </thead>\n"
        "  <tbody>\n"
    )

    body_lines = []
    for row in rows:
        body_lines.append("    <tr>")
        body_lines.append(f"      <td>{cell(row['name'])}</td>")
        body_lines.append(f"      <td>{cell(row['latest'])}</td>")
        body_lines.append(f"      <td>{cell(row['desc'])}</td>")
        body_lines.append(f"      <td><a href=\"{cell(row['url'])}\">{cell(row['url'])}</a></td>")
        body_lines.append(f"      <td><code>{cell(row['composer'])}</code></td>")
        body_lines.append(f"      <td>{cell(row['works'])}</td>")
        body_lines.append("    </tr>")

    footer = "  </tbody>\n</table>"
    return header_html + "\n".join(body_lines) + "\n" + footer


def set_note(text: str, major: int, names: list[str]) -> str:
    """Add, replace or remove the "no compatible release" note for a major."""
    prefix = f"Note: No Drupal {major}-compatible release found"
    note_re = re.compile(rf"^{re.escape(prefix)}.*$\n*", re.M)
    text = note_re.sub("", text)
    if not names:
        return text
    note = f"{prefix} for {', '.join(sorted(names))}."
    return text.replace("\n---\n", f"\n{note}\n\n---\n", 1)


def update_readme(readme_path: Path, sleep_s: float, retries: int = 3) -> tuple[list[str], list[str], list[str]]:
    text = readme_path.read_text()
    match = TABLE_RE.search(text)
    if not match:
        raise ValueError("README table not found")

    table_html = match.group(0)
    parsed = parse_table(table_html)

    updated = []
    no_d11 = []
    no_d12 = []
    pre_d12 = []
    failed = []
    for entry in parsed:
        name = entry["name"]
        try:
            xml_data = fetch_release_history(name, retries=retries)
        except Exception as err:  # pragma: no cover - best-effort network IO
            failed.append(f"{name}: {err}")
            if not core_compat_supports_major(entry["works"], 11):
                no_d11.append(name)
            if not core_compat_supports_major(entry["works"], 12):
                no_d12.append(name)
            updated.append(entry)
            time.sleep(sleep_s)
            continue

        root = ET.fromstring(xml_data)

        releases = []
        for rel in root.findall("./releases/release"):
            version = rel.findtext("version") or ""
            core_compat = rel.findtext("core_compatibility") or ""
            date_text = rel.findtext("date") or "0"
            try:
                date_val = int(date_text)
            except ValueError:
                date_val = 0
            if version and not is_dev(version):
                releases.append(
                    {
                        "version": version,
                        "core_compat": core_compat,
                        "date": date_val,
                    }
                )

        supported = (root.findtext("supported_branches") or "").split(",")
        chosen = choose_release(releases, [b for b in supported if b])

        d11_releases = [
            r for r in releases if core_compat_supports_major(r["core_compat"], 11)
        ]
        d12_releases = [
            r for r in releases if core_compat_supports_major(r["core_compat"], 12)
        ]

        latest_release = chosen["version"] if chosen else entry["latest"]
        works = chosen["core_compat"] if chosen and chosen["core_compat"] else entry["works"]

        if chosen and chosen["version"]:
            constraint = composer_constraint(chosen["version"])
            composer_cmd = f"composer require 'drupal/{name}:{constraint}'"
        else:
            composer_cmd = entry["composer"]

        if not d11_releases:
            no_d11.append(name)
        if not d12_releases:
            no_d12.append(name)
        elif not core_compat_supports_major(works, 12):
            newest = max(d12_releases, key=lambda r: version_key(r["version"]))
            pre_d12.append(f"{name} ({newest['version']})")

        updated.append(
            {
                **entry,
                "latest": latest_release,
                "composer": composer_cmd,
                "works": works,
            }
        )

        time.sleep(sleep_s)

    new_table = build_table(updated)
    text = text[: match.start()] + new_table + text[match.end() :]

    text = set_note(text, 11, no_d11)
    text = set_note(text, 12, no_d12)

    prefix = "Note: Drupal 12 support is only in a release not listed above for"
    text = re.sub(rf"^{prefix}.*$\n*", "", text, flags=re.M)
    if pre_d12:
        note = f"{prefix} {', '.join(sorted(pre_d12))}."
        text = text.replace("\n---\n", f"\n{note}\n\n---\n", 1)

    readme_path.write_text(text)
    return no_d11, no_d12, failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Update README.md module table.")
    parser.add_argument("--sleep", type=float, default=0.2, help="Delay between requests.")
    parser.add_argument("--retries", type=int, default=3, help="Retries per project fetch.")
    args = parser.parse_args()

    no_d11, no_d12, failed = update_readme(README_PATH, args.sleep, retries=args.retries)
    if no_d11:
        print("No Drupal 11-compatible release found for:")
        print(", ".join(sorted(no_d11)))
    if no_d12:
        print("No Drupal 12-compatible release found for:")
        print(", ".join(sorted(no_d12)))
    if failed:
        print("Release-history fetches failed; kept existing README data for:")
        print("\n".join(failed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
