"""
Try the landmark ranking from the terminal.

    python manage.py find_landmark "kanise mar charbel"
    python manage.py find_landmark "mar charbel" --area Jdeideh
    python manage.py find_landmark "spinneys" --near 35.6178 33.9808
"""
from django.contrib.gis.geos import Point
from django.core.management.base import BaseCommand

from wen_api.ranking import rank_landmarks


class Command(BaseCommand):
    help = "Show the top landmarks for a mention"

    def add_arguments(self, parser):
        parser.add_argument("mention", help='text like "kanise mar charbel"')
        parser.add_argument("--area", help="area we already know, e.g. Jdeideh")
        parser.add_argument("--near", nargs=2, type=float, metavar=("LON", "LAT"),
                            help="a point the landmark should be close to")
        parser.add_argument("--limit", type=int, default=3)

    def handle(self, *args, **options):
        near = Point(*options["near"], srid=4326) if options["near"] else None
        results = rank_landmarks(options["mention"], area=options["area"], near=near,
                                 limit=options["limit"])
        if not results:
            self.stdout.write(self.style.WARNING("No landmark found"))
            return

        for i, c in enumerate(results, start=1):
            f = c.features
            self.stdout.write(
                f"{i}. {c.landmark.name} ({c.landmark.area}, {c.landmark.category})  "
                f"score={c.score}\n"
                f"   name={f['name']:.2f} category={f['category']:.0f} area={f['area']:.0f} "
                f"distance={f['distance']:.2f}  matched '{c.matched_alias}'"
            )
