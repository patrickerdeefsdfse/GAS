"""Read-only, role-scoped GPM operating manuals."""
from dataclasses import asdict, dataclass
from functools import lru_cache
import re

from flask import Response, g, jsonify, request, send_file, session

from core import ROOT


@dataclass(frozen=True)
class Section:
    anchor: str
    title: str
    text: str
    keywords: tuple[str, ...] = ()


def manual_path(role, language="zh"):
    filename = "supplier.en.md" if role == "supplier" and language == "en" else role + ".md"
    return ROOT / "help_guides" / filename


@lru_cache(maxsize=4)
def manual_sections(role, language="zh"):
    text = manual_path(role, language).read_text(encoding="utf-8")
    sections = []
    for number, part in enumerate(re.split(r"(?m)^## ", text)[1:], 1):
        heading, _, content = part.partition("\n")
        lines, keywords = [], []
        for line in content.splitlines():
            meta = re.match(r"^(?:关键词|Keywords)[:：]\s*(.*)", line)
            if meta:
                keywords.extend(word.strip() for word in re.split(r"[、,，;；]",meta[1]) if word.strip())
            else:
                lines.append(line)
        sections.append(Section(f"s{number}", heading.strip(), "\n".join(lines).strip(),
                                tuple(dict.fromkeys(keywords))))
    if not sections:
        raise RuntimeError("操作手册缺少章节")
    return tuple(sections)


def guide_role(app, user):
    if user["role"] == "supplier":
        return "supplier"
    if user["role"] in ("reviewer", "reader") and (app.config["AUTH_MODE"] == "local" or session.get("auth_method") == "iam"):
        return "employee"
    return None


def register_help(app):
    @app.get("/api/help")
    @app.get("/api/help/manual")
    def help_manual():
        role = guide_role(app, g.user)
        if role is None:
            return jsonify(error="当前账号无法查看操作手册"), 403
        english = role == "supplier" and request.args.get("lang") == "en"
        language = "en" if english else "zh"
        title = "员工操作手册" if role == "employee" else "供应商操作手册"
        if english:
            title = "Supplier Operations Manual"
        if request.path == "/api/help":
            return jsonify(role=role, title=title,
                           manual_url="/api/help/manual?format=pdf" + ("&lang=en" if english else ""),
                           sections=[asdict(section) for section in manual_sections(role, language)])

        section = request.args.get("section")
        if section is not None:
            for entry in manual_sections(role, language):
                if entry.anchor == section:
                    return Response(entry.title + "\n\n" + entry.text, mimetype="text/plain")
            return jsonify(error="未找到该手册章节"), 404

        path = manual_path(role, language)
        mimetype = "text/markdown"
        if request.args.get("format") == "pdf":
            path = path.with_suffix(".pdf")
            mimetype = "application/pdf"
        return send_file(path, as_attachment=True, download_name=title + path.suffix,
                         mimetype=mimetype, etag=False, max_age=0)
