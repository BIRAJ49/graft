"""Generate pinned, fictional Maven reactors for the local Week 2 replay."""

import os
import subprocess
from pathlib import Path

COORDINATE = "example:client"
CLIENT_TYPE = "example.auth.Client"
OLD = "4.2.0"
FIXED = "4.2.1"
REPOS = {101: "billing", 102: "orders", 103: "search", 104: "reporting", 105: "archive"}
MODULES = ("billing", "ledger")
CALLER_PATH = "billing/src/main/java/example/service/Calls.java"
LOOKALIKE_PATH = "ledger/src/main/java/example/ledger/Unrelated.java"
SEED_PATHS = ("pom.xml", CALLER_PATH)
MAVEN_HEADER = '<project xmlns="http://maven.apache.org/POM/4.0.0">\n  <modelVersion>4.0.0</modelVersion>\n'
BUILD_PROPERTIES = """
  <properties>
    <maven.compiler.release>21</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
    <project.build.outputTimestamp>2026-01-01T00:00:00Z</project.build.outputTimestamp>
  </properties>
"""


def git(root, *args):
    env = {
        "PATH": os.defpath,
        "LC_ALL": "C",
        "TZ": "UTC",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Graft Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@graft.example.invalid",
        "GIT_COMMITTER_NAME": "Graft Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@graft.example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.autocrlf=false", *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def write(root, path, content):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")


def pom(root, path, body):
    write(root, path, MAVEN_HEADER + body + "</project>\n")


def library(root, version):
    parent = f"""
  <groupId>example</groupId>
  <artifactId>library-reactor</artifactId>
  <version>{version}</version>
  <packaging>pom</packaging>
  <modules><module>client</module><module>client-bom</module></modules>
"""
    child = f"""
  <parent><groupId>example</groupId><artifactId>library-reactor</artifactId><version>{version}</version></parent>
"""
    pom(root, "pom.xml", parent + BUILD_PROPERTIES)
    pom(root, "client/pom.xml", child + "  <artifactId>client</artifactId>\n")
    pom(
        root,
        "client-bom/pom.xml",
        child
        + """
  <artifactId>client-bom</artifactId>
  <packaging>pom</packaging>
  <dependencyManagement><dependencies>
    <dependency><groupId>example</groupId><artifactId>client</artifactId><version>${project.version}</version></dependency>
  </dependencies></dependencyManagement>
""",
    )
    method = "scopedTo" if version == FIXED else "forTenant"
    write(
        root,
        "client/src/main/java/example/auth/Client.java",
        f"""package example.auth;

public final class Client {{
    public String {method}(String tenantId) {{
        if (tenantId == null || tenantId.isBlank()) {{
            throw new IllegalArgumentException("A tenant is required");
        }}
        return "scoped:" + tenantId;
    }}
}}
""",
    )


def service(root, name, version):
    props = BUILD_PROPERTIES.replace(
        "</properties>",
        f"  <client.version>{version}</client.version>\n  </properties>",
    )
    pom(
        root,
        "pom.xml",
        f"""
  <groupId>example.fixture</groupId>
  <artifactId>{name}-reactor</artifactId>
  <version>1</version>
  <packaging>pom</packaging>
  <modules><module>billing</module></modules>
  <profiles><profile><id>ci</id><modules><module>ledger</module></modules></profile></profiles>
  <dependencyManagement><dependencies>
    <dependency><groupId>example</groupId><artifactId>client-bom</artifactId>
      <version>${{client.version}}</version><type>pom</type><scope>import</scope></dependency>
  </dependencies></dependencyManagement>
"""
        + props,
    )
    child = f"""
  <parent><groupId>example.fixture</groupId><artifactId>{name}-reactor</artifactId><version>1</version></parent>
"""
    pom(
        root,
        "billing/pom.xml",
        child
        + """
  <artifactId>billing</artifactId>
  <dependencies>
    <dependency><groupId>example</groupId><artifactId>client</artifactId></dependency>
    <dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.12.2</version><scope>test</scope></dependency>
  </dependencies>
""",
    )
    pom(root, "ledger/pom.xml", child + "  <artifactId>ledger</artifactId>\n")
    arg = "workspaceId" if name == "search" else "tenantId"
    method = "scopedTo" if version == FIXED else "forTenant"
    write(
        root,
        CALLER_PATH,
        f"""package example.service;

import example.auth.Client;

public final class Calls {{
    public String resolve(String {arg}) {{
        return new Client().{method}({arg});
    }}
}}
""",
    )
    write(
        root,
        "billing/src/test/java/example/service/CallsTest.java",
        """package example.service;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class CallsTest {
    @Test void keepsTheTenantContext() {
        assertEquals("scoped:tenant-a", new Calls().resolve("tenant-a"));
        assertThrows(IllegalArgumentException.class, () -> new Calls().resolve(""));
    }
}
""",
    )
    write(
        root,
        LOOKALIKE_PATH,
        """package example.ledger;

final class Unrelated {
    String render(String tenantId) {
        return new Formatter().forTenant(tenantId);
    }

    static final class Formatter {
        String forTenant(String input) {
            return "format:" + input;
        }
    }
}
""",
    )
    write(root, ".gitignore", "target/\n")


def generate(root: Path):
    roots = {}
    for version in (OLD, FIXED):
        library(root / "libraries" / version, version)
    for repo_id, name in REPOS.items():
        directory = root / name
        service(directory, name, FIXED if name == "reporting" else OLD)
        git(directory, "init", "-q", "-b", "main", "--object-format=sha1")
        git(directory, "add", ".")
        git(directory, "commit", "-qm", "Fixture base")
        before = git(directory, "rev-parse", "HEAD")
        if repo_id == 101:
            service(directory, name, FIXED)
            git(directory, "add", ".")
            git(directory, "commit", "-qm", "Approved client migration")
        roots[repo_id] = (directory, before, git(directory, "rev-parse", "HEAD"))
    return roots
