import subprocess
import os
import fnmatch
from langchain_openai import ChatOpenAI
import json
import re
from langchain_core.messages import SystemMessage, HumanMessage
from  dotenv import load_dotenv
from typing  import Literal
from pydantic import BaseModel

load_dotenv()


IGNORE = [
    # lockfiles
    "*.lock", "package-lock.json", "pnpm-lock.yaml", "go.sum", "poetry.lock", "Pipfile.lock",
    # build output and dependencies
    "node_modules/*", "*/node_modules/*", "vendor/*", "*/vendor/*", "dist/*", "build/*",
    "target/*", "bin/*", "obj/*", "__pycache__/*", ".venv/*",
    # tests, any language
    "tests/*", "*/tests/*", "test/*", "*/test/*", "__tests__/*",
    "*_test.*", "test_*.*", "*.test.*", "*.spec.*",
    # generated, binary and minified files
    "*.min.js", "*.min.css", "*.snap", "*_pb2.py", "*.pb.go", "*.generated.*",
    "*.png", "*.jpg", "*.svg", "*.ico", "*.pdf",
    # repo housekeeping
    "AGENTS.md", ".gitignore", "CODEOWNERS",
]

IMPORTANT = [
    # dependencies and build, per language
    "package.json", "tsconfig.json", "requirements*.txt", "pyproject.toml", "setup.py",
    "go.mod", "Cargo.toml", "pom.xml", "build.gradle*", "Gemfile", "composer.json",
    "*.csproj", "CMakeLists.txt", "Makefile",
    # containers and infra
    "Dockerfile*", "docker-compose*", "compose.y*ml", "*.tf", "Chart.yaml",
    # CI/CD
    ".github/workflows/*", ".gitlab-ci.yml", "Jenkinsfile", "azure-pipelines.yml",
    ".circleci/*", "bitbucket-pipelines.yml",
    # config and entry points
    ".env.example", "*.config.js", "*.config.ts",
    "main.*", "app.*", "index.*", "__main__.py", "Main.java",
]


RULES = """AGENTS.md is a short file that coding agents read before working in this repo.
Use these sections, in this order:
## Overview (what the project does, 2-3 sentences)
## Folder map (main folders and what each holds)
## How to run (install, run, test commands)
## Architecture (main components and how they connect)
## Conventions (naming, patterns, rules to follow)
## Gotchas (things that break or surprise people)

Rules:
- Keep it under 150 lines.
- Only write what you can see in the input. If you are unsure, leave it out.
- Do not describe things an agent can read directly from the code.
"""

CREATE_SYSTEM = RULES + "\nWrite the complete AGENTS.md. Reply with the markdown only."

UPDATE_SYSTEM = RULES + """
Update only the sections the changes affect. Leave the rest alone.
Return an empty list if nothing needs to change."""


SMALL_DIFF_LINES = 50


llm = ChatOpenAI(
    model="nvidia/nemotron-3-ultra-550b-a55b:free",
    base_url="https://openrouter.ai/api/v1",
    api_key=os.environ["OPENROUTER_API_KEY"],
    max_retries=2,
    extra_body={"reasoning": {"effort": "medium"}},
)


class SectionUpdate(BaseModel):
    heading: Literal["Overview", "Folder map", "How to run", "Architecture", "Conventions", "Gotchas"]
    content: str

class DocUpdates(BaseModel):
    updates: list[SectionUpdate]


structured_llm = llm.with_structured_output(DocUpdates, method="function_calling")


def call_llm(system, user):
    reply = llm.invoke([SystemMessage(content=system), HumanMessage(content=user)])
    return reply.content


def build_update_prompt(doc, commits, deleted, diff):
    return f"""Current AGENTS.md:
{doc}

Commits:
{commits}

Deleted files (remove any mention of these from the doc):
{chr(10).join(deleted) or "none"}

Diff:
{diff}"""


def get_updates(system, user):
    result = structured_llm.invoke([SystemMessage(content=system), HumanMessage(content=user)])
    return result.updates


def apply_updates(doc, updates):
    for u in updates:
        heading = "## " + u.heading
        block = f"{heading}\n{u.content.strip()}\n\n"
        pattern = re.compile(rf"(?ms)^{re.escape(heading)}[ \t]*\n.*?(?=^## |\Z)")
        if pattern.search(doc):
            doc = pattern.sub(lambda m: block, doc, count=1)
        else:
            doc = doc.rstrip("\n") + "\n\n" + block
    return doc.rstrip("\n") + "\n"


def write_doc(text, path="AGENTS.md"):
    with open(path, "w") as f:
        f.write(text)


def repo_snapshot(max_chars=3000):
    files = git("ls-files").splitlines()
    parts = ["File list:\n" + "\n".join(files[:500])]
    key = [f for f in files if matches(f, IMPORTANT) or f.lower() == "readme.md"]
    for f in key[:15]:
        with open(f, errors="ignore") as fh:
            parts.append(f"--- {f} ---\n{fh.read()[:max_chars]}")
    return "\n\n".join(parts)


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def matches(path, patterns):
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def needs_doc_update(kept):
    return any(s in ("A", "D", "R") or matches(path, IMPORTANT) for s, path, _ in kept)


def changed_files(last, head):
    out = git("diff", "--name-status", "-M", last, head)
    files = []
    for line in out.splitlines():
        parts = line.split("\t")
        status = parts[0][0]
        if status == "R":
            files.append((status, parts[2], parts[1]))
        else:
            files.append((status, parts[1], None))
    return files


def get_commits(last, head):
    return git("log", "--oneline", f"{last}..{head}")


def get_file_diff(last, head, path, old_path=None):
    paths = [old_path, path] if old_path else [path]
    return git("diff", "-M", "-w", "--ignore-blank-lines", last, head, "--", *paths)


def function_names(file_diff):
    names = []
    for line in file_diff.splitlines():
        if line.startswith("@@"):
            name = line.split("@@")[-1].strip()   # git puts the enclosing function here
            if name and name not in names:
                names.append(name)
    return names


def build_diff_text(last, head, kept):
    parts = []
    for status, path, old in kept:
        if status == "D":
            continue  # deleted files are sent by name only
        diff = get_file_diff(last, head, path, old_path=old if status == "R" else None)
        if len(diff.splitlines()) <= SMALL_DIFF_LINES:
            parts.append(diff)
        else:
            parts.append(f"{path}: large change. Functions touched: {function_names(diff)}")
    return "\n\n".join(parts)


def read_doc(path="AGENTS.md"):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read()


def commit_doc(path="AGENTS.md"):
    if not git("status", "--porcelain", path):
        print("AGENTS.md unchanged, nothing to commit")
        return
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("add", path)
    git("commit", "-m", "docs: update AGENTS.md [skip ci]")
    git("pull", "--rebase")
    git("push")


def main():
    head_sha = os.getenv("HEAD_SHA") or git("rev-parse", "HEAD")
    last_sha = os.getenv("LAST_SYNC")

    doc = read_doc()

    # First run: create AGENTS.md
    if not doc:
        text = call_llm(CREATE_SYSTEM, repo_snapshot())
        text = (
            text.strip()
            .removeprefix("```markdown")
            .removeprefix("```")
            .removesuffix("```")
            .strip()
        )

        write_doc(text + "\n")

        if os.getenv("CI"):
            commit_doc()

        print("Created AGENTS.md")
        return  # Important: stop execution here

    # No previous SHA available
    if not last_sha or set(last_sha) == {"0"}:
        print("No previous sync SHA found.")

        # Use the previous commit if available
        try:
            last_sha = git("rev-parse", f"{head_sha}^")
        except RuntimeError:
            print("No previous commit available. Skipping incremental update.")
            return

    # Already synchronized
    if last_sha == head_sha:
        print("Up to date")
        return

    changes = changed_files(last_sha, head_sha)
    kept = [c for c in changes if not matches(c[1], IGNORE)]

    if not needs_doc_update(kept):
        print("No doc-relevant changes, skipping the LLM")
        return

    deleted = [path for s, path, _ in kept if s == "D"]
    commits = get_commits(last_sha, head_sha)
    diff = build_diff_text(last_sha, head_sha, kept)

    prompt = build_update_prompt(doc, commits, deleted, diff)
    print("approx tokens:", len(prompt) // 4)

    updates = get_updates(UPDATE_SYSTEM, prompt)

    if not updates:
        print("LLM says nothing to update")
        return

    write_doc(apply_updates(doc, updates))

    if os.getenv("CI"):
        commit_doc()

    print("Updated sections:", [u.heading for u in updates])


if __name__ == "__main__":
    main()