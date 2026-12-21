#!/usr/bin/env python3
"""
Берёт zip (PNG-шки + .txt с маппингом) и генерирует всё для icon pack:
  res/drawable-nodpi/*.png, appfilter.xml, drawable.xml, icons.xml

Формат txt (одна иконка на строку):
    com.whatsapp/com.whatsapp.Main = whatsapp.png
    com.instagram.android = instagram.png        (только пакет - activity угадывается)
Разделитель: =  ->  :  ,  или пробел. Строки с # - комментарии.

Особые файлы в zip (необязательные):
    iconback.png  - подложка под иконки не из пака ("лого зад")
    iconmask.png  - маска
    iconupon.png  - накладка сверху
Если iconback.png нет - создаётся стандартная.

Запуск: python3 tools/generate.py input/icons.zip
"""
import re
import shutil
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from xml.sax.saxutils import quoteattr

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "src" / "main"
RES = MAIN / "res"
ASSETS = MAIN / "assets"
DRAW = RES / "drawable-nodpi"
SPECIAL = ("iconback", "iconmask", "iconupon")
PNG_SIG = b"\x89PNG\r\n\x1a\n"
PKG_RE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")


def warn(msg):
    print(f"WARN: {msg}")


# ---------- мини PNG-энкодер (для стандартной iconback) ----------
def write_png(path, w, h, px):
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            raw += bytes(px(x, y))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    data = (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
    Path(path).write_bytes(data)


def default_iconback(path, size=192, radius=44, color=(242, 242, 247)):
    def inside(fx, fy):
        cx = min(max(fx, radius), size - radius)
        cy = min(max(fy, radius), size - radius)
        return (fx - cx) ** 2 + (fy - cy) ** 2 <= radius ** 2

    def px(x, y):
        n = 3
        hit = sum(inside(x + (i + .5) / n, y + (j + .5) / n) for i in range(n) for j in range(n))
        return (*color, round(255 * hit / (n * n)))

    write_png(path, size, size, px)


# ---------- парсинг ----------
def res_name(stem):
    n = re.sub(r"[^a-z0-9_]", "_", stem.lower())
    n = re.sub(r"_+", "_", n).strip("_") or "icon"
    return "ic_" + n


def parse_component(raw):
    raw = raw.strip().strip("\"'")
    m = re.match(r"ComponentInfo\{(.+)\}$", raw)
    if m:
        raw = m.group(1)
    if "/" in raw:
        pkg, act = raw.split("/", 1)
        if act.startswith("."):
            act = pkg + act
        return pkg, act, False
    return raw, raw + ".MainActivity", True


def parse_mapping(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#;" or line.startswith("//"):
            continue
        m = re.match(r"^(\S+?)\s*(?:=>|->|=|:|,|;|\s)\s*(.+)$", line)
        if not m:
            warn(f"не понял строку: {line}")
            continue
        out.append((m.group(1), m.group(2).strip().strip("\"'")))
    return out


def main():
    zip_path = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "input" / "icons.zip")
    if not zip_path.is_file():
        sys.exit(f"Нет файла {zip_path}")

    # читаем zip (только имена файлов, без путей - защита от zip-slip)
    files, txts = {}, []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = Path(info.filename).name
            if info.is_dir() or not name or name.startswith(".") or "__MACOSX" in info.filename:
                continue
            files[name.lower()] = (name, z.read(info))
            if name.lower().endswith(".txt"):
                txts.append(name.lower())

    # чистим старый вывод
    if DRAW.exists():
        shutil.rmtree(DRAW)
    DRAW.mkdir(parents=True)
    for d in (RES / "xml", RES / "values", ASSETS):
        d.mkdir(parents=True, exist_ok=True)

    # PNG -> drawable
    icons = {}  # lower file name -> resource name
    specials = set()
    for key, (name, data) in sorted(files.items()):
        if not key.endswith(".png"):
            continue
        if not data.startswith(PNG_SIG):
            warn(f"{name} не PNG, пропускаю")
            continue
        stem = key[:-4]
        if stem in SPECIAL:
            rname = stem
            specials.add(stem)
        else:
            rname = res_name(stem)
            icons[key] = rname
        (DRAW / f"{rname}.png").write_bytes(data)

    if "iconback" not in specials:
        default_iconback(DRAW / "iconback.png")
        specials.add("iconback")

    # маппинг
    mapping_name = next((t for t in ("mapping.txt", "icons.txt", "appfilter.txt") if t in txts),
                        txts[0] if txts else None)
    entries = {}  # component -> drawable
    used = set()
    if mapping_name:
        for comp_raw, fname in parse_mapping(files[mapping_name][1].decode("utf-8-sig", "replace")):
            key = fname.lower()
            if key not in icons and key + ".png" in icons:
                key += ".png"
            if key not in icons:
                warn(f"файл '{fname}' для {comp_raw} не найден в zip")
                continue
            pkg, act, guessed = parse_component(comp_raw)
            if guessed:
                warn(f"{pkg}: activity не указана, беру {act} (лучше писать package/activity)")
            entries[f"{pkg}/{act}"] = icons[key]
            used.add(key)
    else:
        warn("в zip нет .txt с маппингом")

    # png с именем-пакетом (com.whatsapp.png) мапятся сами
    for key, rname in icons.items():
        stem = key[:-4]
        if key not in used and PKG_RE.match(stem):
            pkg, act, _ = parse_component(stem)
            warn(f"{key}: автомаппинг по имени файла, activity угадана ({act})")
            entries.setdefault(f"{pkg}/{act}", rname)

    # XML
    scale = "0.8"
    lines = ['<?xml version="1.0" encoding="utf-8"?>', "<resources>",
             '    <iconback img1="iconback" />']
    for tag in ("iconmask", "iconupon"):
        if tag in specials:
            lines.append(f'    <{tag} img1="{tag}" />')
    lines.append(f'    <scale factor="{scale}" />')
    for comp, rname in sorted(entries.items()):
        lines.append(f"    <item component={quoteattr('ComponentInfo{' + comp + '}')} "
                     f"drawable={quoteattr(rname)} />")
    lines.append("</resources>")
    appfilter = "\n".join(lines) + "\n"
    (RES / "xml" / "appfilter.xml").write_text(appfilter, "utf-8")
    (ASSETS / "appfilter.xml").write_text(appfilter, "utf-8")

    names = sorted(set(icons.values()))
    dl = ['<?xml version="1.0" encoding="utf-8"?>', "<resources>", '    <category title="All" />']
    dl += [f'    <item drawable="{n}" />' for n in names]
    dl.append("</resources>")
    drawable_xml = "\n".join(dl) + "\n"
    (RES / "xml" / "drawable.xml").write_text(drawable_xml, "utf-8")
    (ASSETS / "drawable.xml").write_text(drawable_xml, "utf-8")

    iv = ['<?xml version="1.0" encoding="utf-8"?>', "<resources>", '    <string-array name="icon_names">']
    iv += [f"        <item>{n}</item>" for n in names]
    iv += ["    </string-array>", "</resources>"]
    (RES / "values" / "icons.xml").write_text("\n".join(iv) + "\n", "utf-8")

    print(f"OK: иконок {len(names)}, привязок {len(entries)}, "
          f"special: {', '.join(sorted(specials)) or '-'}")


if __name__ == "__main__":
    main()
