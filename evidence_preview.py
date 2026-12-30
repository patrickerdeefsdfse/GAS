"""On-demand evidence pages. No document or rendered page leaves the local service."""

import base64
import re

from flask import Response, jsonify, request

import report_vision
from reports import PDFValidationUnavailable, document_page_count


def preview_response(raw,kind,sha,filename):
    """Called only after the ordinary file route has checked ownership and integrity."""
    mode=request.args["preview"]
    limit=report_vision.MAX_ROHS_PAGES if kind=="TEST" else report_vision.MAX_PAGES
    page=request.args.get("page","")
    if mode=="page":
        if request.args.get("sha")!=sha:
            return jsonify(error="请重新打开档案核对附件版本。"),400
        if not re.fullmatch(r"[1-9][0-9]{0,2}",page) or int(page)>limit:
            return jsonify(error="预览页码无效。"),400
    elif mode!="info":
        return jsonify(error="预览请求无效。"),400

    # Share the isolated worker's concurrency budget with report extraction, but
    # never call the model, send a document to a provider or persist a derivative.
    if not report_vision._render_slot.acquire(timeout=2):
        return jsonify(error="预览服务繁忙，请稍后重试。"),429,{"Retry-After":"3"}
    try:
        if mode=="info":
            count=document_page_count(raw)
            if count>limit:
                return jsonify(error="报告页数超过在线预览上限，请下载原件查看。"),400
            return jsonify(pages=count,sha=sha,filename=filename)
        image=report_vision._render_image(raw,int(page),kind=kind)
        return Response(base64.b64decode(image.split(",",1)[1],validate=True),mimetype="image/png")
    except report_vision.RenderError as exc:
        return jsonify(error=str(exc)),400
    except PDFValidationUnavailable:
        return jsonify(error="预览服务暂时不可用，请稍后重试。"),503
    except ValueError:
        return jsonify(error="无法读取报告页数，原件可能需要打开密码，请下载后核对。"),400
    finally:
        report_vision._render_slot.release()
