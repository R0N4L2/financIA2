"""Mide cuánto contexto consume el arnés de Claude Code de FinancIA2.

Claude Code carga siempre `CLAUDE.md` y el nombre + descripción de cada skill de
`.claude/skills/`; el cuerpo de una skill solo entra cuando se usa. Este script separa
ambas partes y estima tokens (aprox. 1 token cada 3,5 caracteres en español técnico;
es una estimación, no el conteo exacto del tokenizador).

Uso:  python scripts/medir_contexto_claude.py [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CHARS_POR_TOKEN = 3.5

# Presupuestos: si se superan, los tests fallan (ver tests/test_harness_budget.py).
PRESUPUESTO_SIEMPRE_TOKENS = 1300
PRESUPUESTO_DESCRIPCION_CHARS = 250
PRESUPUESTO_SKILL_TOKENS = 1600

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def estimar_tokens(texto: str) -> int:
    return round(len(texto) / CHARS_POR_TOKEN)


@dataclass(frozen=True)
class Skill:
    nombre: str
    descripcion: str
    tokens_descripcion: int
    tokens_cuerpo: int


def leer_skill(ruta: Path) -> Skill:
    texto = ruta.read_text(encoding="utf-8")
    m = _FRONTMATTER.match(texto)
    if not m:
        raise ValueError(f"{ruta}: falta el frontmatter YAML")
    campos = dict(
        linea.split(":", 1) for linea in m.group(1).splitlines() if ":" in linea
    )
    nombre = campos.get("name", "").strip()
    descripcion = campos.get("description", "").strip()
    if not nombre or not descripcion:
        raise ValueError(f"{ruta}: name y description son obligatorios")
    cuerpo = texto[m.end():]
    return Skill(nombre, descripcion, estimar_tokens(f"{nombre}: {descripcion}"), estimar_tokens(cuerpo))


def medir(raiz: Path = RAIZ) -> dict:
    claude_md = (raiz / "CLAUDE.md").read_text(encoding="utf-8")
    skills = [leer_skill(p) for p in sorted((raiz / ".claude" / "skills").glob("*/SKILL.md"))]
    siempre = estimar_tokens(claude_md) + sum(s.tokens_descripcion for s in skills)
    return {
        "claude_md_chars": len(claude_md),
        "claude_md_tokens": estimar_tokens(claude_md),
        "skills": [asdict(s) for s in skills],
        "tokens_siempre_cargados": siempre,
        "presupuesto_siempre_tokens": PRESUPUESTO_SIEMPRE_TOKENS,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="salida en JSON")
    args = parser.parse_args()
    # La consola de Windows (cp1252) no puede imprimir «≈»: forzar UTF-8 en la salida.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    r = medir()
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    print(f"CLAUDE.md: {r['claude_md_chars']} caracteres ≈ {r['claude_md_tokens']} tokens (siempre)")
    for s in r["skills"]:
        print(f"skill {s['nombre']}: descripción ≈ {s['tokens_descripcion']} tokens (siempre), "
              f"cuerpo ≈ {s['tokens_cuerpo']} tokens (solo al usarla)")
    print(f"Total cargado en cada sesión ≈ {r['tokens_siempre_cargados']} tokens "
          f"(presupuesto {r['presupuesto_siempre_tokens']})")


if __name__ == "__main__":
    main()
