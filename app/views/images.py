import asyncio
from textwrap import dedent

from sanic import Blueprint, exceptions, response
from sanic.log import logger
from sanic.request import Request
from sanic_ext import openapi

from .. import helpers, settings, utils
from .helpers import generate_url, render_image
from .schemas import (
    AutomaticRequest,
    CustomRequest,
    ErrorResponse,
    ExampleResponse,
    MemeRequest,
    MemeResponse,
)

blueprint = Blueprint("Images", url_prefix="/images")


@blueprint.get("/")
@openapi.summary("List example memes")
@openapi.parameter(
    "filter", str, "query", description="Part of the template name or example to match"
)
@openapi.response(
    200,
    {"application/json": list[ExampleResponse]},
    "Successfully returned a list of example memes",
)
async def index(request: Request):
    query = request.args.get("filter", "").lower()
    examples = await asyncio.to_thread(helpers.get_example_images, request, query)
    return response.json(
        [{"url": url, "template": template} for url, template, _alt in examples]
    )


@blueprint.post("/")
@openapi.summary("Create a meme from a template")
@openapi.description(dedent("""
        Create a meme by `POST`ing raw text. The response includes a canonical
        `url` field with path escaping applied — prefer this over hand-built
        `GET` URLs when text contains spaces or reserved characters.

        Body fields:
        - `template_id`: Template to render (`GET /templates/`).
        - `text`: Lines of text in order (raw, not escape-encoded). Up to the
          template's `lines` value; pass an empty string for an empty intermediate
          line.
        - `style`: Style names from the template's `styles` field, or HTTPS URLs
          for custom overlay images. When `overlays` > 1, the array sets each slot.
        - `extension`: Output image extension.
        - `redirect`: If true, returns 302 to the canonical URL instead of JSON.
        """))
@openapi.body({"application/json": MemeRequest})
@openapi.response(
    201, {"application/json": MemeResponse}, "Successfully created a meme"
)
@openapi.response(
    400,
    {"application/json": ErrorResponse},
    'Required "template_id" missing in request body',
)
@openapi.response(
    404, {"application/json": ErrorResponse}, 'Specified "template_id" does not exist'
)
async def create(request: Request):
    return await generate_url(request, template_id_required=True)


@blueprint.post("/automatic")
@openapi.exclude(not settings.REMOTE_TRACKING_URL)
@openapi.summary("Create a meme from word or phrase")
@openapi.body({"application/json": AutomaticRequest})
@openapi.response(
    201, {"application/json": MemeResponse}, "Successfully created a meme"
)
@openapi.response(
    400, {"application/json": ErrorResponse}, 'Required "text" missing in request body'
)
async def create_automatic(request: Request):
    if request.form:
        payload = dict(request.form)
    else:
        try:
            payload = request.json or {}
        except exceptions.InvalidUsage:
            payload = {}

    try:
        query = payload["text"]
    except KeyError:
        return response.json({"error": '"text" is required'}, status=400)

    results = await utils.meta.search(request, query, payload.get("safe", True))
    logger.info(f"Found {len(results)} result(s)")
    if not results:
        return response.json({"message": f"No results matched: {query}"}, status=404)

    url = utils.urls.normalize(results[0]["image_url"])
    generator = results[0]["generator"]
    confidence = results[0]["confidence"]
    logger.info(f"Top result: {url} ({generator=} {confidence=})")
    url, _updated = await utils.meta.tokenize(request, url)

    if payload.get("redirect", False):
        return response.redirect(utils.urls.add(url, status="201"))

    return response.json(
        {"url": url, "generator": generator, "confidence": confidence},
        status=201,
    )


@blueprint.post("/custom")
@openapi.summary("Create a meme from any image")
@openapi.body({"application/json": CustomRequest})
@openapi.response(
    201,
    {"application/json": MemeResponse},
    description="Successfully created a meme from a custom image",
)
async def create_custom(request: Request):
    return await generate_url(request)


@blueprint.get("/custom")
@openapi.summary("List popular custom memes")
@openapi.parameter("safe", bool, "query", description="Exclude NSFW results")
@openapi.parameter(
    "filter", str, "query", description="Part of the meme's text to match"
)
@openapi.response(
    200,
    {"application/json": list[MemeResponse]},
    "Successfully returned a list of custom memes",
)
async def index_custom(request: Request):
    query = request.args.get("filter", "").lower()
    safe = utils.urls.flag(request, "safe", True)

    results = await utils.meta.search(request, query, safe, mode="results")
    logger.info(f"Found {len(results)} result(s)")
    if not results:
        return response.json({"message": f"No results matched: {query}"}, status=404)

    items = []
    for result in results:
        url = utils.urls.normalize(result["image_url"])
        url, _updated = await utils.meta.tokenize(request, url)
        items.append({"url": url})

    return response.json(items, status=200)


IMAGE_PARAMETERS = [
    (
        "style",
        str,
        "Variant from the template options or an image URL for a custom overlay.",
    ),
    (
        "font",
        str,
        "Font `id` or `alias` overriding the template default.",
    ),
    (
        "layout",
        str,
        "Alternate `top` layout places all text at the top of the image.",
    ),
    (
        "width",
        int,
        "Output width in pixels.",
    ),
    (
        "height",
        int,
        "Output height in pixels.",
    ),
    (
        "color",
        str,
        "Comma-separated HTML color names or hex codes.",
    ),
    (
        "background",
        str,
        "Custom background image URL. Composes with `style=<url>` overlays.",
    ),
    (
        "center",
        str,
        "Comma-separated `<x>,<y>` ratio for overlay center within its slot.",
    ),
    (
        "scale",
        float,
        "Multiplier applied to the overlay's default size.",
    ),
    (
        "frames",
        int,
        "Maximum number of frames to render in animated output.",
    ),
    (
        "watermark",
        str,
        "Overlay text drawn in the image corner. Authenticated requests may set a custom string, or `none` to disable the watermark.",
    ),
    (
        "status",
        int,
        "Override the HTTP response status code. Most clients should not need to set this directly.",
    ),
]


def image_parameters(handler):
    """Document the query parameters shared by the image display routes."""
    for name, kind, description in reversed(IMAGE_PARAMETERS):
        decorator = openapi.parameter(name, kind, "query", description=description)
        handler = decorator(handler)
    return handler


@blueprint.get(r"/<template_filename:.+\.\w+>")
@openapi.summary("Display a template background")
@openapi.parameter(
    "template_filename",
    str,
    "path",
    description=dedent("""
        Template ID and image format: `<template_id>.<extension>`. This is the
        canonical empty-template render and matches the `blank` field on
        `GET /templates/{id}`. Use this when a client just wants the background.
        The same query parameters as `/images/{template_id}/{text_filepath}`
        apply.
        """),
)
@image_parameters
@openapi.response(
    200, {"image/*": bytes}, "Successfully displayed a template background"
)
@openapi.response(404, {"image/*": bytes}, "Template not found")
@openapi.response(415, {"image/*": bytes}, "Unable to download image URL")
@openapi.response(
    422,
    {"image/*": bytes},
    "Invalid style for template or no image URL specified for custom template",
)
async def detail_blank(request: Request, template_filename: str):
    template_id, extension = template_filename.rsplit(".", 1)

    if (
        request.args.get("style") == "animated"
        and extension not in settings.ANIMATED_EXTENSIONS
    ):
        # TODO: Move this pattern to utils
        params = {k: v for k, v in request.args.items() if k != "style"}
        url = request.app.url_for(
            "Images.detail_blank",
            template_filename=template_id + ".gif",
            **params,
        )
        return response.redirect(utils.urls.clean(url), status=301)

    url, updated = await utils.meta.tokenize(request, request.url)
    if updated:
        return response.redirect(url, status=302)

    watermark, updated = await utils.meta.get_watermark(request)
    if updated:
        # TODO: Move this pattern to utils
        params = {k: v for k, v in request.args.items() if k != "watermark"}
        url = request.app.url_for(
            "Images.detail_blank",
            template_filename=template_filename,
            **params,
        )
        return response.redirect(utils.urls.clean(url), status=302)

    return await render_image(
        request, template_id, watermark=watermark, extension=extension
    )


@blueprint.get(r"/<template_id:slug>/<text_filepath:[^/].*\.\w+>")
@openapi.summary("Display a custom meme")
@openapi.parameter(
    "text_filepath",
    str,
    "path",
    description=dedent("""
        Lines of text and output extension:
        `<line1>/<line2>/.../<line_n>.<extension>`, where `n` is at most the
        template's `lines` value (`GET /templates/{id}`). Trailing lines may be
        omitted; pass `_` for an empty intermediate line. Path segments must be
        escape-encoded; prefer `POST /images/` with raw `text` and use the
        canonical `url` from the response.
        """),
)
@openapi.parameter("template_id", str, "path", description="ID of a meme template")
@image_parameters
@openapi.response(200, {"image/*": bytes}, "Successfully displayed a custom meme")
@openapi.response(404, {"image/*": bytes}, "Template not found")
@openapi.response(414, {"image/*": bytes}, "Custom text too long (length >200)")
@openapi.response(415, {"image/*": bytes}, "Unable to download image URL")
@openapi.response(
    422,
    {"image/*": bytes},
    "Invalid style for template or no image URL specified for custom template",
)
async def detail_text(request: Request, template_id: str, text_filepath: str):
    text_paths, extension = text_filepath.rsplit(".", 1)

    if (
        request.args.get("style") == "animated"
        and extension not in settings.ANIMATED_EXTENSIONS
    ):
        # TODO: Move this pattern to utils
        params = {k: v for k, v in request.args.items() if k != "style"}
        url = request.app.url_for(
            "Images.detail_text",
            template_id=template_id,
            text_filepath=text_paths + ".gif",
            **params,
        )
        return response.redirect(utils.urls.clean(url), status=301)

    slug, updated = utils.text.normalize(text_paths)
    if updated:
        url = request.app.url_for(
            "Images.detail_text",
            template_id=template_id,
            text_filepath=slug + "." + extension,
            **request.args,
        )
        return response.redirect(utils.urls.clean(url), status=301)

    url, updated = await utils.meta.tokenize(request, request.url)
    if updated:
        return response.redirect(url, status=302)

    watermark, updated = await utils.meta.get_watermark(request)
    if updated:
        # TODO: Move this pattern to utils
        params = {k: v for k, v in request.args.items() if k != "watermark"}
        url = request.app.url_for(
            "Images.detail_text",
            template_id=template_id,
            text_filepath=slug + "." + extension,
            **params,
        )
        return response.redirect(utils.urls.clean(url), status=302)

    return await render_image(request, template_id, slug, watermark, extension)
