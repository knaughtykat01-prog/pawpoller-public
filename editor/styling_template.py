"""The Styled HTML template (STYLEDTEMPLATE, 4.93.4).

Styled HTML and the PDF are filled from a template: the story archive's own
``Reference_Guides/Styling/HTML_CSS/STYLING_REFERENCE.md`` when it has one, else ``DEFAULT`` below, the same
template's HTML. Without the fallback only an archive that holds that file got Styled HTML, the PDF or a theme
save: on every other install "Make the files again" ended in an error, and the theme editor in a 500.
"""
from pathlib import Path


def path(archive: Path) -> Path:
    return archive / "Reference_Guides" / "Styling" / "HTML_CSS" / "STYLING_REFERENCE.md"


def template(archive: Path) -> str:
    """The archive's template, or the default when it has none (or it can't be read)."""
    p = path(archive)
    try:
        if p.is_file():
            return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        pass
    return DEFAULT


DEFAULT = """<!DOCTYPE html>
<html lang="en">

<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{STORY_TITLE}}</title>
    <style>
        @page {
            margin: 2cm;
            size: A4;
        }

        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }

        body {
            font-family: Georgia, 'Times New Roman', serif;
            font-size: 16px;
            line-height: 1.85;
            color: {{TEXT_COLOUR}};
            background: {{BACKGROUND}};
            padding: 3rem 1.5rem;
            max-width: 720px;
            margin: 0 auto;
        }

        /* Title */
        .story-title {
            text-align: center;
            font-size: 2.8rem;
            font-weight: normal;
            letter-spacing: 0.08em;
            margin-bottom: 0.5rem;
            color: {{TITLE_COLOUR}};
            font-variant: small-caps;
            {{TITLE_TEXT_SHADOW}}
        }

        .byline {
            text-align: center !important;
            font-style: italic;
            font-size: 1.1rem;
            color: {{BYLINE_COLOUR}};
            margin-bottom: 0.8rem;
            letter-spacing: 0.04em;
        }

        .title-rule {
            width: 120px;
            height: 2px;
            background: {{ACCENT_COLOUR}};
            margin: 0 auto 2rem;
            border: none;
        }

        /* Warning Page */
        .warning-page {
            text-align: center;
            margin-bottom: 4rem;
            padding-bottom: 3rem;
            page-break-after: always;
        }

        .warning-heading {
            font-size: 1.1rem;
            font-weight: bold;
            letter-spacing: 0.12em;
            color: {{WARNING_HEADING_COLOUR}};
            margin-bottom: 2rem;
            margin-top: 1rem;
            text-align: center !important;
        }

        .warning-body {
            font-size: 1rem;
            line-height: 1.8;
            color: {{WARNING_BODY_COLOUR}};
            max-width: 520px;
            margin: 0 auto;
            text-align: center;
        }

        .warning-divider {
            width: 180px;
            height: 1px;
            background: {{ACCENT_COLOUR}};
            margin: 2.5rem auto;
            border: none;
        }

        .disclaimer-heading {
            font-size: 1.1rem;
            font-weight: bold;
            letter-spacing: 0.12em;
            color: {{DISCLAIMER_HEADING_COLOUR}};
            margin-bottom: 2rem;
            text-align: center !important;
        }

        .disclaimer-body {
            font-size: 1rem;
            line-height: 1.8;
            color: {{WARNING_BODY_COLOUR}};
            max-width: 520px;
            margin: 0 auto;
            text-align: center;
        }

        /* Story Text */
        p {
            margin-bottom: 1rem;
            text-align: justify;
            hyphens: auto;
        }

        em {
            font-style: italic;
        }

        /* Section Breaks */
        .section-break {
            text-align: center;
            margin: 2.5rem 0;
            font-size: 1.2rem;
            letter-spacing: 0.6em;
            color: {{ACCENT_COLOUR}};
            user-select: none;
        }

        /* Text Messages */
        .text-message {
            border-radius: 14px;
            padding: 0.8rem 1.2rem;
            margin: 1rem 0;
            font-family: 'Segoe UI', Helvetica, Arial, sans-serif;
            font-size: 0.92rem;
            line-height: 1.5;
            max-width: 85%;
            text-align: left;
            box-shadow: 0 1px 4px rgba(0, 0, 0, 0.06);
            background: rgba(255, 255, 255, 0.08);
        }

        .text-message strong {
            display: block;
            font-size: 0.8rem;
            margin-bottom: 0.3rem;
            color: {{ACCENT_COLOUR}};
            letter-spacing: 0.03em;
        }

        .text-message.sent {
            background: {{TEXT_SENT_COLOUR}}22;
            margin-left: auto;
            border-left: 2px solid {{TEXT_SENT_COLOUR}}66;
        }

        .text-message.received {
            background: {{TEXT_RECEIVED_COLOUR}}22;
            margin-right: auto;
            border-left: 2px solid {{TEXT_RECEIVED_COLOUR}}66;
        }

        /* Phone Display */
        .phone-display {
            text-align: center;
            font-family: 'Segoe UI', Helvetica, Arial, sans-serif;
            font-size: 1.3rem;
            font-weight: bold;
            color: {{ACCENT_COLOUR}};
            background: rgba(255, 255, 255, 0.06);
            padding: 0.8rem 2rem;
            border-radius: 16px;
            display: inline-block;
            margin: 1rem auto;
            box-shadow: 0 2px 12px rgba(0, 0, 0, 0.15);
        }

        .phone-display-wrap {
            text-align: center;
            margin: 1.5rem 0;
        }

        /* Story End */
        .story-end {
            text-align: center;
            margin-top: 3rem;
            padding-top: 2rem;
            font-size: 1.1rem;
            font-variant: small-caps;
            letter-spacing: 0.15em;
            color: {{STORY_END_COLOUR}};
        }

        .story-end p {
            text-align: center;
        }

        .end-rule {
            width: 80px;
            height: 2px;
            background: {{ACCENT_COLOUR}};
            margin: 0 auto 1.5rem;
            border: none;
        }

        .signature {
            text-align: center !important;
            font-style: italic;
            font-size: 1rem;
            color: {{SIGNATURE_COLOUR}};
            margin-top: 1.5rem;
            letter-spacing: 0.08em;
        }

        {{PRINT_STYLES}}
    </style>
</head>

<body>
<div class="print-container">

    <div class="warning-page">
        <h1 class="story-title">{{STORY_TITLE}}</h1>
        <p class="byline">by {{AUTHOR_NAME}}</p>
        <hr class="title-rule">

        <p class="warning-heading">{{WARNING_ICON}} CONTENT WARNING {{WARNING_ICON}}</p>

        <p class="warning-body">
            {{CONTENT_WARNING_TEXT}}
        </p>

        <hr class="warning-divider">

        <p class="disclaimer-heading">DISCLAIMER</p>

        <p class="disclaimer-body">
            {{DISCLAIMER_TEXT}}
        </p>

        {{OPTIONAL_EXTRA_DISCLAIMERS}}
    </div>

    {{STORY_PARAGRAPHS}}

    <div class="story-end">
        <hr class="end-rule">
        <p>THE END</p>
        <p class="signature">~ {{AUTHOR_NAME}} ~</p>
    </div>

</div>
</body>

</html>
"""
