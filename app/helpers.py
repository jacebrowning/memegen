import subprocess
from functools import cache
from pathlib import Path

from sanic import Request

from . import settings, utils
from .models import Template


def get_valid_templates(
    request: Request, query: str = "", animated: bool | None = None
) -> list[dict]:
    templates: list[Template] = Template.objects.filter(valid=True, _exclude="_custom")
    if query:
        templates = [t for t in templates if t.matches(query)]
    else:
        templates = sorted(templates)
    if animated is True:
        templates = [t for t in templates if "animated" in t.styles]
    elif animated is False:
        templates = [t for t in templates if "animated" not in t.styles]
    return [template.jsonify(request) for template in templates]


@cache
def _get_added_times() -> dict[str, int]:
    """Map template IDs to the Unix time their config was first committed."""
    root = Path(__file__).parent.parent
    try:
        output = subprocess.run(
            [
                "git",
                "log",
                "--diff-filter=A",
                "--name-only",
                "--format=@%ct",
                "--",
                "templates/*/config.yml",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}

    times: dict[str, int] = {}
    timestamp = 0
    for line in output.splitlines():
        if line.startswith("@"):
            timestamp = int(line[1:])
        elif line:
            # Commits are listed newest first, so the oldest one wins
            times[line.split("/")[1]] = timestamp
    return times


def get_example_images(
    request: Request, query: str = "", *, animated: bool | None = None
) -> list[tuple[str, str, str]]:
    templates = Template.objects.filter(valid=True, _exclude="_custom")
    if query:
        templates = [t for t in templates if t.matches(query)]
    elif settings.DEBUG:
        added = _get_added_times()
        templates = sorted(templates, key=lambda t: (-added.get(t.id, 0), t.id))
    else:
        templates = sorted(templates)

    if animated is None:
        animated = utils.urls.flag(request, "animated")
        exact = True
    else:
        exact = False

    images = []
    for template in templates:
        if exact and animated is True and "animated" not in template.styles:
            continue
        if exact and animated is False and "animated" in template.styles:
            continue

        if animated is True:
            extension = settings.DEFAULT_ANIMATED_EXTENSION
        elif "animated" in template.styles and animated is not False:
            extension = settings.DEFAULT_ANIMATED_EXTENSION
        else:
            extension = settings.DEFAULT_STATIC_EXTENSION

        example = template.build_example_url(request, extension=extension)
        self = template.build_self_url(request)
        alt = get_alt_text(template.example, name=template.name)
        images.append((example, self, alt))

    return images


def get_test_images(request: Request) -> list[tuple[str, str]]:
    animated = utils.urls.flag(request, "animated")
    if animated:
        images = [
            image
            for image in settings.TEST_IMAGES
            if image[2] in settings.ANIMATED_EXTENSIONS
        ]
    else:
        images = settings.TEST_IMAGES

    return [
        (
            request.app.url_for(
                "Images.detail_text",
                template_id=id,
                text_filepath=utils.text.encode(lines) + "." + extension,
            ),
            get_alt_text(lines),
        )
        for id, lines, extension in images
    ]


def get_alt_text(lines: list[str], *, name: str = "") -> str:
    text = " / ".join(line for line in lines if line)
    if name and text:
        return f"{name}: {text}"
    return name or text
