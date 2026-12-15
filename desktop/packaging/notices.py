"""Assemble the notices from the locked target graph and verified upstream texts."""

from functools import cache
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


DESKTOP = Path(__file__).resolve().parents[1]
BUN = "oven-sh/bun/744846f844374847c902b5e7fd59b4342a51ef99"
# WEBKIT_VERSION in Bun's scripts/build/deps/webkit.ts at the revision above.
WEBKIT = "oven-sh/WebKit/2e2aa2290fac856d6f451ceacb58f7f5b44dd057"
RUNTIME_TEXTS = {
    f"{BUN}/LICENSE.md": "b9caf52728691b4057e371232c221a132883198be2f3d2ddf92c90404c984b1a",
    f"{BUN}/packages/bun-usockets/LICENSE": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    f"{BUN}/packages/bun-uws/LICENSE": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    f"{BUN}/src/clap/LICENSE": "88d9b4eb60579c191ec391ca04c16130572d7eedc4a86daa58bf28c6e14c9bcd",
    f"{WEBKIT}/Source/JavaScriptCore/COPYING.LIB": "5094ecb9c9dcd0eadc34f3c11511d9b5535063032bc150164ecd1a5d5a445547",
    f"{WEBKIT}/Source/WebCore/LICENSE-APPLE": "0b5d3a7cc325942567373b0ecd757d07c132e0ebd7c97bfc63f7e1a76094edb4",
    f"{WEBKIT}/Source/WebCore/LICENSE-LGPL-2": "7555fa34bc131a75ca56d65c40cc1ea8f9515d23e353d4c15d58573a042f7805",
    f"{WEBKIT}/Source/WebCore/LICENSE-LGPL-2.1": "f2b3bd09663381deb99721109d22b47af1213bb43007a8b56a06c6375c8050ce",
    f"{WEBKIT}/Source/WTF/LICENSE-LLVM.txt": "f72b120d1385408e9e380acc020756eb6ba1b461d66c328ea67327ba08d7dcfd",
    f"{WEBKIT}/Source/WTF/LICENSE-libc++.txt": "c1938c0e9e90639d1e8f5a7f6bebaab83a3642e0ee44295a4c69934686d0bda8",
    f"{WEBKIT}/Source/WTF/LICENSE-dragonbox.txt": "9bb1036ef8dcb42c59e2a23c9e465f43e75003e06898faf0edd18de662f3ecb8",
    f"{WEBKIT}/Source/WTF/LICENSE-simde.txt": "75ce0a8c5a7bff42fbd6f8f3b469b518132132c4f4948fb8d02b1ccb5d0df9d8",
}


@cache
def upstream(path, digest):
    data = subprocess.check_output([
        "curl", "-fsSL", "--retry", "3", "--max-time", "60",
        f"https://raw.githubusercontent.com/{path}",
    ])
    if hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError(f"SHA-256 mismatch for {path}")
    return data.decode("utf-8")


def mit_terms():
    # Unprefixed MIT terms; names/attribution are supplied by the index.
    return upstream("AccessKit/accesskit/f3026222559c7f5f46d8f25cb7404de68eb149f0/LICENSE-MIT",
                    "23f18e03dc49df91622fe2a76176497404e46ced8a715d9d2b67a7446571cca3")


def crate_texts(pkg, directory, rune, rust):
    name = pkg["name"]
    files = [p for p in directory.iterdir() if p.is_file() and p.name.lower().startswith(
        ("license", "licence", "unlicense", "notice", "copyright", "copying")
    )]
    if pkg["license_file"]:
        files.append(directory / pkg["license_file"])
    # Rune's own crates (including procwatch) inherit its workspace license.
    # Vendored crates such as rune-accesskit-windows keep their upstream terms.
    if directory.parent in (rune / "crates", rune / "themes") and not files:
        files.append(rune / "LICENSE")
    if name == "rune-highlights":
        files.append(directory / "vendor/LICENSE.md")
    if name == "tracing-core":
        files.append(directory / "src/spin/LICENSE")
    if files:
        return [p.read_text(encoding="utf-8") for p in sorted(files, key=lambda p: p.name)]

    # These packages omit the workspace license from the published crate.
    # Keep exceptions explicit; a new omission should fail the package job.
    if name in ("accesskit", "accesskit_consumer", "rune-accesskit-windows", "rune-accesskit-macos",
                "rune-accesskit-unix", "rune-accesskit-atspi-common", "dispatch"):
        return [mit_terms()]
    if name in ("gl_generator", "khronos_api", "spirv", "wasmparser"):
        return [(rust / "licenses/Apache-2.0.txt").read_text(encoding="utf-8")]
    if name == "taffy":
        return [upstream("DioxusLabs/taffy/0064bd54cbe38bf1d8bcd6ec6ab0704d45fb048a/LICENSE",
                         "f97daf1a0124413dccf399a4e6626b4b74acd05282f80b6d64ac82225650b77a")]
    if name == "profiling":
        return [upstream("aclysma/profiling/8271551172eb6fa4cba47369aedd93790c623df9/LICENSE-MIT",
                         "c8167fdeeed46d3f244d3f85c5bf998ce889343691c32be2c61a8bc4b5c08333")]
    if name == "clipboard-win":
        return [upstream("DoumanAsh/clipboard-win/ed27008ae5d1f10cfbb266de039f0fb35fd05a56/LICENSE",
                         "c9bff75738922193e67fa726fa225535870d2aa1059f91452c411736284ad566")]
    if pkg["repository"] == "https://github.com/madsmtm/objc2":
        # The older workspace includes Steven Sheldon's MIT notice; the newer
        # one keeps the terms by reference and adds the Apple SDK notice.
        return [
            upstream("madsmtm/objc2/4fc083f1c6d6784577e38b0ee8dbd344481e2fd2/LICENSE.txt",
                     "e353f37b12aefbb9f9b29490e837cfee05d9bda70804b3562839a3285c1df1e5"),
            upstream("madsmtm/objc2/7b1abfd750a2cacaea71d6a56ecfb83cb7de560b/LICENSE.md",
                     "7f976f7e9cb2d87df7230606feb932c3f21ac0e664045a775b600046ff850c54"),
        ]
    raise RuntimeError(f"Missing license for {name} {pkg['version']}")


def notices(target, jj_version, bun_revision, rust):
    metadata = json.loads(subprocess.check_output([
        "cargo", "metadata", "--locked", "--format-version=1", "--filter-platform", target,
    ], cwd=DESKTOP))
    packages = [p for p in metadata["packages"] if p["id"] != metadata["resolve"]["root"]]
    rune_pkg = next(p for p in packages if p["name"] == "rune")
    rune = Path(rune_pkg["manifest_path"]).parents[2]
    features = next(n["features"] for n in metadata["resolve"]["nodes"] if n["id"] == rune_pkg["id"])
    if "tooling" in features:
        raise RuntimeError("Rune's scripting CLI must be disabled for distribution")

    # Index identical license texts once. No timestamps or local Cargo paths.
    texts = {}
    index = []

    def add(label, *contents):
        refs = []
        for text in contents:
            text = text.replace("\r\n", "\n").strip("\n")
            if not text.strip():
                raise RuntimeError(f"Empty license for {label}")
            refs.append(texts.setdefault(text, len(texts) + 1))
        index.append(f"{label}  " + " ".join(f"[{n}]" for n in refs))

    index.append(f"Rust dependencies ({target}, including build dependencies)\n")
    for p in sorted(packages, key=lambda p: (p["name"], p["version"])):
        directory = Path(p["manifest_path"]).parent
        label = f"{p['name']} {p['version']} — {p['license'] or 'see license file'}"
        if p["authors"]:
            label += " — " + ", ".join(p["authors"])
        add(label, *crate_texts(p, directory, rune, rust))

    index.append(f"\nRune and embedded fonts ({rune_pkg['source']})\n")
    add("Rune third-party notices", (rune / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))
    fonts = rune / "themes/opencode/assets/fonts"
    for font in ("Inter", "IBM Plex Mono"):
        path = fonts / f"{font.replace(' ', '')}-LICENSE.txt"
        add(f"{font} — SIL Open Font License 1.1", path.read_text(encoding="utf-8"))

    if not BUN.split("/")[-1].startswith(bun_revision.split("+")[1]):
        raise RuntimeError("Update Bun and WebKit notices for this Bun revision")
    index.append("\nBun and WebKit\n")
    add(f"Bun {bun_revision} — Oven and contributors — MIT", mit_terms())
    for path, digest in RUNTIME_TEXTS.items():
        add(f"https://raw.githubusercontent.com/{path}", upstream(path, digest))

    return f"""JJ Evolved — third-party notices

Jujutsu (jj) {jj_version}: https://github.com/jj-vcs/jj/tree/v{jj_version}
See jj-LICENSE.txt from the bundled release.
Rust standard library: see Rust-COPYRIGHT-library.html.

The repository service embeds Bun, including JavaScriptCore and WebCore
from WebKit. Source and instructions for rebuilding with a modified library:
https://github.com/oven-sh/bun/tree/{BUN.split('/')[-1]}
https://github.com/oven-sh/WebKit/tree/{WEBKIT.split('/')[-1]}
Follow Bun's LICENSE.md below to rebuild Bun. Using that rebuilt bun, run:
bun build --compile --no-compile-autoload-dotenv --no-compile-autoload-bunfig jj-evolved-repository.mjs --outfile jj-evolved-repository
On Windows use --windows-hide-console and append .exe to the output filename.
The .mjs input is supplied next to these notices.

""" + "\n".join(index) + "\n" + "".join(f"\n===== [{n}] =====\n\n{text}\n" for text, n in texts.items())


def write_notices(resources, target, jj_version, bun_revision):
    sysroot = subprocess.check_output(["rustc", "--print", "sysroot"], cwd=DESKTOP).decode().strip()
    rust = Path(sysroot) / "share/doc/rust"
    shutil.copyfile(rust / "COPYRIGHT-library.html", resources / "Rust-COPYRIGHT-library.html")
    text = notices(target, jj_version, bun_revision, rust)
    (resources / "THIRD-PARTY-NOTICES.txt").write_text(text, encoding="utf-8", newline="\n")
