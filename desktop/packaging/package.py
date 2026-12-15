"""Build, smoke-test and package JJ Evolved on the target machine."""

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

HERE = Path(__file__).resolve().parent
DESKTOP = HERE.parent
ROOT = DESKTOP.parent
TARGET = DESKTOP / "target"
DIST = DESKTOP / "dist"
VERSION = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
# Keep the marketing version stable and distinguish test builds and reruns.
BUILD = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))
ATTEMPT = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
PACKAGE_VERSION = f"{VERSION}-ci.{BUILD}.{ATTEMPT}" if BUILD else VERSION
WINDOWS_VERSION = f"{VERSION}.{BUILD}"
APP = "JJ Evolved"
GUI = "jj-evolved-desktop"
SERVICE = "jj-evolved-repository"
WINDOWS_TARGET = "x86_64-pc-windows-msvc"
JJ_VERSION = "0.47.1"
BUN_REVISION = "1.4.2+744846f84"
# SHA-256 digests of the original archives from jj-vcs/jj's GitHub release.
JJ_ARCHIVES = {
    "aarch64-apple-darwin.tar.gz": "50129b527f7cd6aef82aebd4bb2b670bb56766adc509ef3279c4327aa3592255",
    "x86_64-pc-windows-msvc.zip": "72f9f80bc99d07a7f48d5f219cf5bab91f7e906e4b53f6c827948e646cd1152f",
    "x86_64-unknown-linux-musl.tar.gz": "d4b657f622ee50929c8916466dfa3d6a6c17a0a32b50e7b2c793707ec9ebcad7",
}


def run(*args, cwd=ROOT, **kwargs):
    return subprocess.run(args, check=True, cwd=cwd, **kwargs)


def check_pins():
    native = ROOT / "native"
    deps = tomllib.loads((native / "Cargo.toml").read_text(encoding="utf-8"))["dependencies"]
    for name in ("jj-cli", "jj-lib"):
        if deps[name]["version"] != f"={JJ_VERSION}":
            raise RuntimeError(f"Bundled jj {JJ_VERSION} differs from {name} pin in native/Cargo.toml")
    helper = (native / "src/main.rs").read_text(encoding="utf-8")
    if f'const JJ_VERSION: &str = "{JJ_VERSION}";' not in helper.splitlines():
        raise RuntimeError("Bundled jj differs from native/src/main.rs JJ_VERSION")
    revision = run("bun", "--revision", stdout=subprocess.PIPE, text=True).stdout.strip()
    if revision != BUN_REVISION:
        raise RuntimeError(f"Expected Bun {BUN_REVISION} for the bundled notices, got {revision}")
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        raise RuntimeError("Use a numeric X.Y.Z desktop version")


def download(url, digest):
    data = run("curl", "-fsSL", "--retry", "3", "--max-time", "180", url, stdout=subprocess.PIPE).stdout
    if hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError(f"SHA-256 mismatch for {url}")
    return data


def bundle_jj(archive, binaries, resources):
    name = f"jj-v{JJ_VERSION}-{archive}"
    url = f"https://github.com/jj-vcs/jj/releases/download/v{JJ_VERSION}/{name}"
    data = download(url, JJ_ARCHIVES[archive])
    if archive.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as release:
            (binaries / "jj.exe").write_bytes(release.read("jj.exe"))
            license_text = release.read("LICENSE")
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as release:
            (binaries / "jj").write_bytes(release.extractfile("./jj").read())
            (binaries / "jj").chmod(0o755)
            license_text = release.extractfile("./LICENSE").read()
    (resources / "jj-LICENSE.txt").write_bytes(license_text)


def icon(dest):
    from PIL import Image
    import resvg_py

    png = resvg_py.svg_to_bytes(svg_path=str(HERE / "icon.svg"))
    with Image.open(io.BytesIO(png)) as image:
        image.save(dest)  # Pillow writes all resolutions for both ICO and ICNS.


def release_cargo(command, *args, **kwargs):
    env = os.environ.copy()
    target = []
    if os.name == "nt":
        # Only target crates get the static CRT. Cargo's host proc macros
        # must still be buildable as DLLs, even on a native Windows runner.
        target = ["--target", WINDOWS_TARGET]
        env.pop("CARGO_ENCODED_RUSTFLAGS", None)
        env["RUSTFLAGS"] = f'{env.get("RUSTFLAGS", "")} -Ctarget-feature=+crt-static'.strip()
    return run("cargo", command, "--release", "--locked", "--manifest-path", DESKTOP / "Cargo.toml",
               "--target-dir", TARGET, "--bin", GUI, *target, *args, env=env, **kwargs)


def smoke(binaries):
    suffix = ".exe" if os.name == "nt" else ""
    jj = binaries / f"jj{suffix}"
    service = binaries / f"{SERVICE}{suffix}"
    with tempfile.TemporaryDirectory(prefix="JJ Evolved smoke ") as tmp:
        repo = Path(tmp) / "sample repo"
        # Do not let a developer's jj, Bun, helper or configuration mask packaging errors.
        env = os.environ.copy()
        # Match the launcher's PATH prefix (desktop/src/bridge.rs).
        env.update(PATH=str(binaries), JJ_CONFIG="", JJ_EVOLVED_HELPER="off",
                   HOME=tmp, XDG_CONFIG_HOME=tmp, APPDATA=tmp, LOCALAPPDATA=tmp)
        version = run(jj, "--version", cwd=tmp, env=env, stdout=subprocess.PIPE).stdout.decode()
        if version.strip().split("-")[0] != f"jj {JJ_VERSION}":
            raise RuntimeError(f"Unexpected bundled version: {version}")
        run(jj, "git", "init", repo, cwd=tmp, env=env, timeout=30)
        request = {"requestId": 1, "op": "open", "path": str(repo), "limit": 200, "revset": ""}
        response = run(service, cwd=tmp, env=env, timeout=60, stdout=subprocess.PIPE,
                       input=(json.dumps(request) + "\n").encode())
        reply = json.loads(response.stdout)
        revisions = reply.get("result", {}).get("revisions")
        if reply.get("requestId") != 1 or not isinstance(revisions, list) or not revisions:
            raise RuntimeError(f"Failed to open the smoke repository: {reply}")
        print(f"{version.strip()}: opened {len(revisions)} revisions")

        # Drive Rune's windowless runtime with the packaged service and jj. Keep
        # the test executable out of the signed bundle and Bun off PATH.
        built = release_cargo("test", "--no-run", "--message-format=json", stdout=subprocess.PIPE)
        artifacts = (json.loads(line) for line in built.stdout.splitlines())
        test_path = next(a["executable"] for a in artifacts
                         if a.get("executable") and a["target"]["name"] == GUI and a["profile"]["test"])
        for item in (service, jj):
            shutil.copy2(item, tmp)
        test = shutil.copy2(test_path, tmp)
        env.update(JJ_USER="Desktop Test", JJ_EMAIL="test@example.com", JJ_EVOLVED_DESKTOP_CONFIG="")
        run(test, cwd=tmp, env=env, timeout=180)


def dependencies(archive, binaries, resources, *, target=None):
    if __package__:
        from .notices import write_notices
    else:
        from notices import write_notices

    target = target or archive.split(".", 1)[0]
    host = run("rustc", "--print", "host-tuple", stdout=subprocess.PIPE, text=True).stdout.strip()
    if host != target:
        raise RuntimeError(f"Use a native {target} Rust toolchain")
    bundle_jj(archive, binaries, resources)
    write_notices(resources, target, JJ_VERSION, BUN_REVISION)


def build(binaries, suffix="", link_args=(), bun_args=(), *, resources=None):
    release_cargo("rustc", *link_args)
    output = TARGET / WINDOWS_TARGET if os.name == "nt" else TARGET
    shutil.copy2(output / "release" / f"{GUI}{suffix}", binaries)
    # Ship the exact application input separately so a modified Bun/WebKit
    # can be substituted without having to extract scripts from an executable.
    service_js = (resources or binaries) / f"{SERVICE}.mjs"
    run("bun", "build", "--target=bun", "--production", "desktop/bridge.ts", "--outfile", service_js)
    run("bun", "build", "--compile", "--no-compile-autoload-dotenv", "--no-compile-autoload-bunfig",
        *bun_args, service_js, "--outfile", binaries / f"{SERVICE}{suffix}")


def macos(stage):
    app = stage / f"{APP}.app"
    contents = app / "Contents"
    binaries = contents / "MacOS"
    resources = contents / "Resources"
    binaries.mkdir(parents=True)
    resources.mkdir()
    icon(resources / "AppIcon.icns")
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleDisplayName": APP,
        "CFBundleExecutable": GUI,
        "CFBundleIconFile": "AppIcon.icns",
        "CFBundleIdentifier": "com.github.jacobabahn.jj-evolved",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": f"{BUILD}.{ATTEMPT}" if BUILD else "1",
        "LSMinimumSystemVersion": "13.0",  # Bun 1.4.2 arm64 deployment target
        "NSHighResolutionCapable": True,
    }))
    dependencies("aarch64-apple-darwin.tar.gz", binaries, resources)
    build(binaries, resources=resources)
    # Sign nested executables before sealing the bundle. No Developer ID is required.
    for item in (binaries / "jj", binaries / SERVICE, app):
        run("codesign", "--force", "--sign", "-", item)
    run("codesign", "--verify", "--deep", "--strict", app)
    smoke(binaries)
    name = f"jj-evolved-{PACKAGE_VERSION}-macos-arm64"
    run("ditto", "-c", "-k", "--keepParent", app, DIST / f"{name}.app.zip")
    (stage / "Applications").symlink_to("/Applications")
    run("hdiutil", "create", "-ov", "-volname", APP, "-srcfolder", stage,
        "-format", "UDZO", DIST / f"{name}.dmg")


def check_windows_runtime(binaries, tools):
    dumpbin = shutil.which("dumpbin.exe")
    if not dumpbin:
        vswhere = tools / "Microsoft Visual Studio/Installer/vswhere.exe"
        paths = run(vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                    "-find", r"VC\Tools\MSVC\**\bin\Hostx64\x64\dumpbin.exe", "-utf8",
                    stdout=subprocess.PIPE).stdout.decode("utf-8-sig").splitlines()
        if not paths:
            raise RuntimeError("Install the MSVC x64 tools or put dumpbin.exe on PATH.")
        dumpbin = paths[0]
    for name in (GUI, SERVICE, "jj"):
        exe = binaries / f"{name}.exe"
        output = run(dumpbin, "/nologo", "/dependents", exe, stdout=subprocess.PIPE).stdout
        imports = re.findall(rb"(?im)^\s*([\w.-]+\.dll)\s*$", output)
        if not imports:
            raise RuntimeError(f"Could not read DLL imports from {exe}")
        for dll in imports:
            if re.match(rb"(?i)(vcruntime|msvcp|msvcr|concrt|vcomp)\d", dll):
                raise RuntimeError(f"{exe} requires the VC++ redistributable: {dll.decode()}")


def windows(stage):
    binaries = stage / APP
    binaries.mkdir()
    dependencies("x86_64-pc-windows-msvc.zip", binaries, binaries)
    app_icon = stage / "AppIcon.ico"
    icon(app_icon)
    # Pass the SDK resource only to the final executable's linker.
    tools = Path(os.environ["ProgramFiles(x86)"])
    sdk = tools / "Windows Kits/10/bin"
    rc = shutil.which("rc.exe") or max(sdk.glob("10.*/x64/rc.exe"), default=None)
    if not rc:
        raise SystemExit("Install the Windows SDK or put rc.exe on PATH.")
    rc_file = stage / "app.rc"
    rc_file.write_text(f"""1 ICON "AppIcon.ico"
1 VERSIONINFO
FILEVERSION {WINDOWS_VERSION.replace(".", ",")}
PRODUCTVERSION {WINDOWS_VERSION.replace(".", ",")}
FILETYPE 1
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904B0"
    BEGIN
      VALUE "FileDescription", "{APP}"
      VALUE "FileVersion", "{WINDOWS_VERSION}"
      VALUE "ProductName", "{APP}"
      VALUE "ProductVersion", "{PACKAGE_VERSION}"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
""", encoding="ascii")
    # Include both inputs in the link argument so Cargo relinks when either changes.
    digest = hashlib.sha256(app_icon.read_bytes() + rc_file.read_bytes()).hexdigest()
    resource = stage / f"{digest[:16]}.res"
    run(rc, "/nologo", "/fo", resource, "app.rc", cwd=stage)
    build(binaries, ".exe", ("--", "-C", f"link-arg={resource}"),
          ("--windows-hide-console", f"--windows-icon={app_icon}", f"--windows-version={WINDOWS_VERSION}"))
    check_windows_runtime(binaries, tools)
    smoke(binaries)
    name = f"jj-evolved-{PACKAGE_VERSION}-windows-x64"
    shutil.make_archive(str(DIST / f"{name}-portable"), "zip", stage, APP)
    iscc = shutil.which("ISCC.exe") or tools / "Inno Setup 6/ISCC.exe"
    run(iscc, "/Qp", f"/DAppVersion={PACKAGE_VERSION}", f"/DFileVersion={WINDOWS_VERSION}", f"/DPayload={binaries}",
        f"/DAppIcon={app_icon}", f"/O{DIST}", f"/F{name}-setup", HERE / "installer.iss")


def debian_package(stage, root, binaries):
    # Compute the minimum glibc and libgcc versions on the build host.
    # Rune also loads its window and graphics libraries at runtime.
    (stage / "debian/control").write_text(f"Source: {GUI}\n\nPackage: {GUI}\nArchitecture: amd64\n")
    deps = run("dpkg-shlibdeps", "-O", binaries / GUI, binaries / SERVICE,
               cwd=stage, text=True, stdout=subprocess.PIPE).stdout.strip()
    if not deps.startswith("shlibs:Depends=") or "libc6 (" not in deps:
        raise RuntimeError(f"Unexpected shared library dependencies: {deps}")
    version = PACKAGE_VERSION.replace("-ci.", "~ci.")
    deb = DIST / f"{GUI}_{version}_amd64.deb"
    control = root / "DEBIAN/control"
    control.parent.mkdir()
    control.write_text(f"""Package: {GUI}
Version: {version}
Architecture: amd64
Section: vcs
Priority: optional
Maintainer: JJ Evolved contributors <jacobabahn@users.noreply.github.com>
Homepage: https://github.com/jacobabahn/jj-evolved
Depends: {deps.split('=', 1)[1]}, libvulkan1, libwayland-client0, libxkbcommon-x11-0, libx11-xcb1, libxcursor1, libxi6, libxrandr2
Recommends: git, xdg-desktop-portal, mesa-vulkan-drivers | vulkan-icd
Description: Native desktop client for Jujutsu
 Browse revision graphs, inspect diffs and preview history rewrites.
 Includes a private copy of jj {JJ_VERSION}.
""", encoding="utf-8")
    run("dpkg-deb", "--root-owner-group", "-Zxz", "-z3", "--build", root, deb)
    shutil.rmtree(control.parent)
    return deb


def appimage(stage, root, entry, artwork, name):
    # A type-2 AppImage is the static runtime followed by a SquashFS AppDir.
    # Reuse the Debian tree, with relative links so it can mount anywhere.
    runtime = download("https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64",
                       "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d")
    (root / "AppImage-LICENSE.txt").write_bytes(download(
        "https://raw.githubusercontent.com/AppImage/type2-runtime/dd6cebedcbddde9c82f89b011e8e1d40b6e43868/LICENSE",
        "aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1"))
    (root / "AppRun").symlink_to(f"usr/bin/{GUI}")
    (root / entry.name).symlink_to(entry.relative_to(root))
    (root / artwork.name).symlink_to(artwork.relative_to(root))
    (root / ".DirIcon").symlink_to(artwork.name)
    payload = stage / "app.squashfs"
    run("mksquashfs", root, payload, "-noappend", "-all-root", "-no-progress", "-comp", "zstd",
        "-Xcompression-level", "8")
    image = DIST / f"{name}.AppImage"
    with image.open("wb") as out, payload.open("rb") as src:
        out.write(runtime)
        shutil.copyfileobj(src, out)
    image.chmod(0o755)
    return image


def linux(stage):
    # Only the GUI goes on the user's PATH. Linux resolves current_exe()
    # through the symlink, so the service and jj stay private to the app.
    root = stage / "debian" / GUI
    binaries = root / "usr/lib" / GUI
    binaries.mkdir(parents=True)
    dependencies("x86_64-unknown-linux-musl.tar.gz", binaries, binaries, target="x86_64-unknown-linux-gnu")
    build(binaries)
    (binaries / GUI).chmod(0o755)
    smoke(binaries)

    name = f"jj-evolved-{PACKAGE_VERSION}-linux-x64"
    portable = DIST / f"{name}-portable.tar.gz"
    run("tar", "--owner=0", "--group=0", "--numeric-owner", "-czf", portable, "-C", binaries.parent, GUI)

    launcher = root / "usr/bin" / GUI
    launcher.parent.mkdir()
    launcher.symlink_to(f"../lib/{GUI}/{GUI}")
    entry = root / "usr/share/applications" / f"{GUI}.desktop"
    entry.parent.mkdir(parents=True)
    shutil.copyfile(HERE / entry.name, entry)
    run("desktop-file-validate", entry)
    artwork = root / "usr/share/icons/hicolor/scalable/apps" / f"{GUI}.svg"
    artwork.parent.mkdir(parents=True)
    shutil.copyfile(HERE / "icon.svg", artwork)

    deb = debian_package(stage, root, binaries)
    image = appimage(stage, root, entry, artwork, name)
    run("xvfb-run", "-a", "-s", "-screen 0 1440x900x24", sys.executable, HERE / "linux_smoke.py",
        binaries / "jj", portable, deb, image)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-pins"]:
        check_pins()
        sys.exit(0)
    host = (platform.system(), platform.machine().lower())
    package = {("Darwin", "arm64"): macos, ("Windows", "amd64"): windows, ("Linux", "x86_64"): linux}.get(host)
    if not package:
        raise SystemExit("Build natively on Apple Silicon, Windows x64 or Linux x64.")
    if package is linux:
        os.umask(0o022)  # Normalize system directory permissions inside the .deb.
    check_pins()
    stage = TARGET / "package"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    DIST.mkdir(exist_ok=True)
    package(stage)
    print(f"Packages: {DIST}")
