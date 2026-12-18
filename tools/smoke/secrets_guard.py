"""Секрет-гард: падает, если в отслеживаемых файлах найден секрет (A2, ревизия 5,
BASELINE §22 п. 31).

Правила (детерминированные):
  NAME   — файл с именем .env / .env.* (кроме .env.example), каталог secrets/
           с содержимым, файлы *.pem/*.key/*.dump;
  PEM    — блок «BEGIN ... PRIVATE KEY» в содержимом;
  URL    — строка подключения к БД с паролем вне allowlist (плейсхолдеры
           {var}/${var}/$var допустимы);
  LITERAL— присваивание ИМЯ_С_КЛЮЧЕВОМ_СЛОВОМ = "литерал" (ПРОПИСНЫЕ имена
           PASSWORD/TOKEN/SECRET, значение в кавычках, 8+ символов) вне allowlist.

Allowlist — известные синтетические значения разработки/CI/демо (документация
.env.example, compose-профиль, тестовые аккаунты). Они не секреты; всё,
что не попало в список, — находка и провал CI.

Запуск: python tools/smoke/secrets_guard.py  (выход 0 — чисто, 1 — находки).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", ".venv-work", ".venv-repo",
    "var", "artifacts", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".eggs", "demo-screens",
}
SKIP_NAMES = {".env.example"}  # шаблон: его синтетика задокументирована

# Синтетика разработки: дефолты .env.example (-local), compose-профиль
# (-compose), админ контейнеров CI/сандбокса, тест/демо-аккаунты.
ALLOW_PASSWORDS = {
    "postgres",
    "owner-local", "app-local", "orgs-local", "equipment-local",
    "telemetry-local", "reports-local", "reports-worker-local",
    "own-compose", "app-compose", "orgs-compose", "equipment-compose",
    "telemetry-compose", "reports-compose", "reports-worker-compose",
    "dev-internal-token", "test-internal-token",
    "Passw0rd123", "Smoke1234", "Demo1234", "Bench1234",
}

TEXT_SUFFIXES = {
    ".py", ".ts", ".tsx", ".sh", ".bash", ".sql", ".yml", ".yaml", ".json",
    ".md", ".conf", ".cfg", ".ini", ".toml", ".mmd", ".html", ".css",
}
TEXT_NAMES = {".env.example", ".example", "Dockerfile", ".dockerignore", ".gitignore"}
MAX_TEXT_BYTES = 2 * 1024 * 1024

RE_PEM = re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----")
RE_URL = re.compile(r"(?:postgres(?:ql)?(?:\+psycopg)?|rediss?|amqps?)://[^:/@\s]+:([^@\s/]+)@")
# ПРОПИСНЫЕ имена констант вида *_PASSWORD/_TOKEN/_SECRET = "литерал";
# регистр важен: аннотации token: str и локальные переменные не проходят.
RE_LITERAL = re.compile(
    r'(?m)^[ \t]*["\']?[A-Z0-9_]*(?:PASSWORD|TOKEN|SECRET)[A-Z0-9_]*["\']?[ \t]*[:=][ \t]*["\']([^\s"\';]{8,})["\']'
)
RE_PLACEHOLDER = re.compile(r"^[\$\{][A-Za-z_][A-Za-z0-9_]*[\}\]?$]*$")


def _is_allowed(value: str) -> bool:
    return value in ALLOW_PASSWORDS or RE_PLACEHOLDER.match(value) is not None


def _text_lines(path: Path) -> list[tuple[int, str]]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    if len(raw) > MAX_TEXT_BYTES or b"\x00" in raw[:4096]:
        return []
    try:
        return list(enumerate(raw.decode("utf-8", errors="replace").splitlines(), start=1))
    except Exception:  # noqa: BLE001 - нечитаемое пропускаем (сканирует NAME)
        return []


def _walk_tree() -> list[Path]:
    """Обход дерева с обрезкой служебных каталогов; корневой runtime-.env
    пропускается как var/ (в git-режиме его и так нет в ls-files)."""
    import os

    found: list[Path] = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in sorted(files):
            path = Path(base) / name
            if path == ROOT / ".env":
                continue
            found.append(path)
    return found


def _tracked_files() -> list[Path]:
    """В git-репозитории — точно отслеживаемые файлы (git ls-files);
    иначе — обход дерева."""
    git_dir = ROOT / ".git"
    if git_dir.exists():
        try:
            out = subprocess.run(  # noqa: S603 - фиксированный argv
                ["git", "-C", str(ROOT), "ls-files", "-z"],
                capture_output=True, check=True, timeout=30,
            ).stdout
            files = [ROOT / p for p in out.decode().split("\0") if p]
            if files:
                return files
        except Exception:  # noqa: BLE001 - без git работаем обходом
            pass
    return _walk_tree()


def scan() -> list[str]:
    findings: list[str] = []
    scanned = 0
    for path in _tracked_files():
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts[:-1]):
            continue
        if "secrets" in rel.parts[:-1]:
            findings.append(f"NAME  {rel}: каталог secrets/ с содержимым")
            continue
        name = rel.name
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            findings.append(f"NAME  {rel}: файл окружения в дереве (допустим только .env.example)")
            continue
        if name.endswith((".pem", ".key", ".dump")):
            findings.append(f"NAME  {rel}: файл секретного формата (.{name.split('.')[-1]})")
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and name not in TEXT_NAMES:
            continue
        scanned += 1
        for lineno, line in _text_lines(path):
            if RE_PEM.search(line):
                findings.append(f"PEM   {rel}:{lineno}: приватный ключ в содержимом")
                continue
            for match in RE_URL.finditer(line):
                password = match.group(1)
                if not _is_allowed(password):
                    findings.append(
                        f"URL   {rel}:{lineno}: пароль в строке подключения "
                        f"вне allowlist ({password[:2]}***)"
                    )
            if "://" in line:
                continue  # строки-URL проверяет только правило URL
            for match in RE_LITERAL.finditer(line):
                value = match.group(1).rstrip("\"'").rstrip(",")
                if not _is_allowed(value):
                    findings.append(
                        f"LITERAL {rel}:{lineno}: литерал секрета "
                        f"вне allowlist ({value[:2]}***)"
                    )
    if not findings:
        print(f"SECRETS GUARD: OK ({scanned} текстовых файлов просканировано)")
    else:
        print(f"SECRETS GUARD: FAIL — {len(findings)} находок в {scanned} файлах:")
        for item in findings:
            print(f"  {item}")
        print(
            "\nЕсли это синтетика разработки — внесите значение в ALLOW_PASSWORDS "
            "с комментарием; если реальный секрет — уберите из дерева и храните в .env."
        )
    return findings


if __name__ == "__main__":
    sys.exit(1 if scan() else 0)
