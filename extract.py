"""Build a Pages artifact from a trusted release. Never run or unpack its scripts."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import stat
import zipfile
import zlib


SITE = "https://isaacmiera27-svg.github.io/The-Living-Keep-Play/"
MIB = 1024 * 1024
CHUNK = 8 * MIB
ART = ("Company.webp", "Guardian.png", "Sniper.png", "Pyromancer.png",
       "Priest.png", "Tinkerer.png", "valley.png")
EXPECTED = {"index.html", "PLAY.txt", "Keep/code.js", "Keep/atlas.js", "Keep/engine.js"}
EXPECTED.update("Keep/" + name for name in ART)
PRIVATE = re.compile(
    r"pixl_[a-f0-9]{32}|(?:gh[pousr]_|github_pat_|sk-proj-)[\w-]{20,}|"
    r"-----BEGIN [^-]*PRIVATE KEY-----|https?://[^/\s]+@|"
    r"[a-z]:[\\/]+Users[\\/]+|/(?:home|Users)/[^/\s]+/",
    re.IGNORECASE,
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate JSON field")
    return result


def read_channel(path, version):
    require(path.stat().st_size <= 2 * MIB, "Oversized channel")
    raw = path.read_bytes()
    channel = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    require(isinstance(channel, dict) and channel.keys() == {"version", "html", "signature"}
            and channel["version"] == version and isinstance(channel["html"], str)
            and isinstance(channel["signature"], str), "Unexpected channel format or version")
    # Clients verify the signature. Preserve the exact release bytes for them.
    require(len(base64.b64decode(channel["signature"], validate=True)) == 64,
            "Invalid signature format")
    html = channel["html"]
    require(not PRIVATE.search(html), "Possible private data in channel")
    return raw, html


def protocol(html, version):
    require(re.findall(r'id="releaseVersion">([^<]*)<', html) == [version],
            "Player release label disagrees with tag")
    matches = re.findall(r"const version='(party2-[a-z0-9]+)'", html)
    require(len(matches) == 1, "Missing or ambiguous co-op version")
    return matches[0]


def packed_part(archive, key, build):
    script = archive.read("Keep/" + key + ".js").strip()
    prefix = b"window.keepPart="
    require(script.startswith(prefix) and script.endswith(b";"), "Unexpected part wrapper")
    part = json.loads(script[len(prefix):-1], object_pairs_hook=unique_object)
    require(part["version"] == build and part["name"] == key, "Mixed player parts")
    length, encoded = part["data"]
    require(type(length) is int and 0 < length <= 256 * MIB, "Invalid part length")
    data = base64.b64decode(encoded, validate=True)
    gunzip = zlib.decompressobj(16 + zlib.MAX_WBITS)
    require(len(gunzip.decompress(data, length + 1)) == length
            and gunzip.eof and not gunzip.unused_data, "Invalid compressed part")
    return length, data


def manifest(html, name):
    matches = re.findall(r"\bconst\s+" + name + r"\s*=\s*(\{.*?\})\s*;", html, re.DOTALL)
    require(len(matches) == 1, "Missing or ambiguous " + name + " manifest")
    return json.loads(matches[0], object_pairs_hook=unique_object)


def player_files(archive, html, version):
    entries = archive.infolist()
    require(len(entries) == len(EXPECTED) and {f.orig_filename for f in entries} == EXPECTED,
            "Unexpected player ZIP contents")
    require(sum(f.file_size for f in entries) <= 256 * MIB and all(
        stat.S_IFMT(f.external_attr >> 16) in (0, stat.S_IFREG)
        and not f.flag_bits & 1 and f.file_size > 0 for f in entries
    ), "Unsafe or oversized ZIP member")
    build = protocol(archive.read("index.html").decode("utf-8"), version)
    require(protocol(html, version) == build, "Co-op version mismatch")
    require(archive.read("PLAY.txt").startswith(f"The Living Keep {version} - ".encode()),
            "Incorrect instructions version")

    base = SITE + version + "/Keep/"
    files, assets, integrity = {}, {}, {}

    def add(key, extension, data):
        digest = hashlib.sha256(data).digest()
        name = f"{key}-{digest.hex()[:16]}.{extension}"
        files[name] = data
        integrity[base + name] = "sha256-" + base64.b64encode(digest).decode("ascii")
        return base + name

    for key in ("code", "atlas"):
        length, data = packed_part(archive, key, build)
        urls = [add(key, "bin", data[pos:pos + CHUNK]) for pos in range(0, len(data), CHUNK)]
        assets[key] = {"length": length, "files": urls}
    engine = archive.read("Keep/engine.js")
    marker = 'window.keepPart={"version":"' + build + '","name":"engine","data":null};'
    require(engine.rstrip().endswith(marker.encode()), "Incorrect engine version")
    assets["engine"] = add("engine", "js", engine)
    require(manifest(html, "assets") == assets, "Asset paths or lengths differ from ZIP")
    require(manifest(html, "integrity") == integrity, "Asset integrity differs from ZIP")
    for image in ART:
        require(f'"{base}{image}"' in html, "Missing versioned image URL for " + image)
        files[image] = archive.read("Keep/" + image)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("channel", type=Path)
    parser.add_argument("version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", args.version), "Invalid release tag")
    require(not args.output.is_symlink() and
            (not args.output.exists() or not any(args.output.iterdir())), "Use an empty output folder")
    raw, html = read_channel(args.channel, args.version)
    with zipfile.ZipFile(args.archive) as archive:
        files = player_files(archive, html, args.version)

    keep = args.output / args.version / "Keep"
    keep.mkdir(parents=True)
    for name, data in files.items():
        (keep / name).write_bytes(data)
    (args.output / "index.html").write_bytes(html.encode("utf-8"))
    (args.output / "channel.json").write_bytes(raw)
    print(f"Verified {args.version} and prepared {len(files)} player assets.")


if __name__ == "__main__":
    main()
