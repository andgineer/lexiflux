"""Word export to CSV file."""

import csv
import io

from django.core.files.base import ContentFile
from django.db.models import QuerySet
from django.utils import timezone

from lexiflux.anki.anki_common import sentence_with
from lexiflux.models import Language, TranslationHistory


def export_words_to_csv_file(
    language: Language,
    terms: QuerySet[TranslationHistory],
) -> tuple[ContentFile, str]:
    """Export words to a CSV file."""
    filename = f"lexiflux_{language.google_code}_{timezone.now().strftime('%Y%m%d%H%M%S')}.csv"

    output = io.StringIO()
    writer = csv.writer(output)

    # Write header
    writer.writerow(["Term", "Translation", "Language", "Translation Language", "Sentence"])

    for term in terms:
        writer.writerow(
            [
                term.term,
                term.translation,
                term.source_language.name,
                term.target_language.name,
                sentence_with(term.context, "_____"),
            ],
        )

    output.seek(0)
    content_file = ContentFile(output.getvalue().encode("utf-8"), name=filename)

    return content_file, filename
