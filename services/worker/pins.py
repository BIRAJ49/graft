"""Explicit enrollment and verification of local synthetic toolchain and cache inputs."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import rfc8785

from domain.artifacts import open_object, sha
from services.api.config import ROOT
from services.worker.fixtures import FIXED, OLD, generate

MAVEN_VERSION = "3.10.2"
DEPENDENCY_PLUGIN = "org.apache.maven.plugins:maven-dependency-plugin:3.11.0"
WORKER_POM = ROOT / "services/java-worker/pom.xml"


def file_sha(path):
    with path.open("rb") as f:
        return "sha256:" + hashlib.file_digest(f, "sha256").hexdigest()


def tree_digest(root):
    entries = {}
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            entries[str(p.relative_to(root))] = {"link": os.readlink(p)}
        elif p.is_file():
            entries[str(p.relative_to(root))] = {"digest": file_sha(p)}
    return sha(rfc8785.dumps(entries))


def toolchain(maven, java):
    maven, java = Path(maven).resolve(), Path(java).resolve()
    if (maven.name, java.name) != ("mvn", "java"):
        raise ValueError("Use distribution bin/mvn and JDK bin/java")
    home = java.parent.parent
    return dict(
        maven_distribution=tree_digest(maven.parent.parent), jdk_image=tree_digest(home)
    )


POLICY = dict(
    version=1,
    mirrors=[
        dict(
            mirror_id="central",
            endpoint="https://repo.maven.apache.org/maven2",
            access="public",
        )
    ],
    routes=[dict(group_prefix="org", mirror_id="central", required_access="public")],
    default_public_mirror="central",
    artifact_integrity="require_pinned_digest",
)


def profile(pins):
    return dict(
        version=1,
        reactor_root=".",
        modules=["billing", "ledger"],
        active_profiles=["ci"],
        **pins,
        package_policy=sha(rfc8785.dumps(POLICY)),
        checks=["compile", "unit", "behavior"],
    )


SETTINGS = """<settings><mirrors><mirror><id>central</id><mirrorOf>*</mirrorOf>
<url>https://repo.maven.apache.org/maven2</url></mirror></mirrors></settings>"""


def tool_environment(java, home):
    # Build tools only need the pinned JDK, system utilities, and a disposable home.
    return {
        "PATH": os.defpath,
        "HOME": str(home),
        "JAVA_HOME": str(Path(java).resolve().parent.parent),
        "LC_ALL": "C",
        "TZ": "UTC",
        "MAVEN_SKIP_RC": "1",
    }


def maven_run(maven, java, cwd, cache, settings, *args):
    home = cache.with_name(cache.name + "-home")
    home.mkdir(exist_ok=True)
    env = tool_environment(java, home)
    env["MAVEN_OPTS"] = f'-Duser.home="{home}"'
    return subprocess.run(
        [
            str(maven),
            "-B",
            "-ntp",
            "-s",
            str(settings),
            "-gs",
            str(settings),
            "-Dmaven.repo.local=" + str(cache),
            *args,
        ],
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=300,
    )


def require(result):
    if result.returncode:
        raise RuntimeError(result.stdout[-6000:])
    return result.stdout


def verify_versions(maven, java, root, cache, settings):
    version = require(maven_run(maven, java, root, cache, settings, "-version"))
    if not (
        re.search(
            r"Apache Maven " + re.escape(MAVEN_VERSION) + r"(?=\s|\x1b|$)", version
        )
        and "Java version: 21." in version
    ):
        raise RuntimeError(f"Requires JDK 21 and Maven {MAVEN_VERSION}")


def archive(cache, output):
    # Keep only immutable artifact bytes and Maven's origin markers. No timestamps or resolver failure state.
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as f:
        tmp = Path(f.name)
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
        for p in sorted(cache.rglob("*")):
            if p.is_file() and (
                p.suffix in (".jar", ".pom") or p.name == "_remote.repositories"
            ):
                data = p.read_bytes()
                if p.name == "_remote.repositories":
                    data = (
                        "\n".join(
                            sorted(
                                line
                                for line in data.decode().splitlines()
                                if line and not line.startswith("#")
                            )
                        )
                        + "\n"
                    ).encode()
                z.writestr(zipfile.ZipInfo(p.relative_to(cache).as_posix()), data)
    digest = file_sha(tmp)
    try:
        os.link(tmp, output / digest[7:])
    except FileExistsError:
        verify_cache(output, digest)
    finally:
        tmp.unlink()
    return digest


MAX_CACHE_BYTES = 512 * 1024 * 1024


def verify_cache(output, key):
    with open_object(output, key, max_bytes=MAX_CACHE_BYTES) as source:
        if "sha256:" + hashlib.file_digest(source, "sha256").hexdigest() != key:
            raise RuntimeError("Enrolled cache digest mismatch")


def unpack(output, key, dest):
    with open_object(output, key, max_bytes=MAX_CACHE_BYTES) as source:
        if "sha256:" + hashlib.file_digest(source, "sha256").hexdigest() != key:
            raise RuntimeError("Cache archive digest mismatch")
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            if (
                len(members) > 20_000
                or sum(member.file_size for member in members) > MAX_CACHE_BYTES
            ):
                raise RuntimeError("Cache archive exceeds extraction limits")
            seen = set()
            for member in members:
                name = member.orig_filename
                path = PurePosixPath(name)
                if (
                    member.is_dir()
                    or path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or "\0" in name
                    or str(path) != name
                    or name in seen
                    or (
                        path.suffix not in (".jar", ".pom")
                        and path.name != "_remote.repositories"
                    )
                ):
                    raise RuntimeError("Unsafe cache member")
                seen.add(name)
            dest.mkdir(parents=True, exist_ok=False)
            archive.extractall(dest)


def enroll(output, maven, java):
    """Networked preparation exclusively for the generated, trusted fixtures."""
    output.mkdir(parents=True, exist_ok=True)
    lock_path = output / "lock.json"
    if lock_path.exists():
        raise RuntimeError(
            "Lock already enrolled; use a new evidence directory to re-enroll"
        )
    pins = toolchain(maven, java)
    with tempfile.TemporaryDirectory(prefix="graft-enroll-") as tmp:
        root = Path(tmp)
        settings = root / "settings.xml"
        settings.write_text(SETTINGS)
        verify_versions(maven, java, root, root / "worker-cache", settings)
        repos = generate(root / "repos")
        caches = {}
        for version, rid in ((OLD, 102), (FIXED, 104)):
            cache = root / ("cache-" + version)
            require(
                maven_run(
                    maven,
                    java,
                    root / "repos/libraries" / version,
                    cache,
                    settings,
                    "install",
                )
            )
            path = repos[rid][0]
            require(
                maven_run(
                    maven,
                    java,
                    path,
                    cache,
                    settings,
                    "-Pci",
                    "test",
                    f"{DEPENDENCY_PLUGIN}:tree",
                )
            )
            caches[version] = archive(cache, output)
        # Compile worker in a disposable copy, resolving its own dependencies independently.
        worker = root / "worker"
        shutil.copytree(
            ROOT / "services/java-worker",
            worker,
            ignore=shutil.ignore_patterns("target"),
        )
        cache = root / "worker-cache"
        require(
            maven_run(
                maven,
                java,
                worker,
                cache,
                settings,
                "test",
                f"{DEPENDENCY_PLUGIN}:build-classpath",
                "-Dmdep.outputFile=target/classpath.txt",
            )
        )
        caches["worker"] = archive(cache, output)
    lock = dict(
        version=2,
        profile=profile(pins),
        package_policy=POLICY,
        caches=caches,
        worker_pom=file_sha(WORKER_POM),
        dependency_plugin=DEPENDENCY_PLUGIN,
        environment="synthetic-local-native-not-oci",
    )
    with lock_path.open("xb") as handle:
        handle.write(rfc8785.dumps(lock))
    return lock


def load_lock(output, maven, java):
    lock = json.loads((output / "lock.json").read_text())
    if (
        lock.get("version") != 2
        or lock.get("worker_pom") != file_sha(WORKER_POM)
        or lock.get("dependency_plugin") != DEPENDENCY_PLUGIN
    ):
        raise RuntimeError(
            "Worker dependency pins changed; enroll a new evidence directory"
        )
    if (
        lock["profile"] != profile(toolchain(maven, java))
        or lock["package_policy"] != POLICY
    ):
        raise RuntimeError("Installed toolchain or policy differs from enrolled lock")
    for key in lock["caches"].values():
        verify_cache(output, key)
    return lock
