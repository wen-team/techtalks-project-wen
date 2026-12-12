import csv
import json
import random
import re
from pathlib import Path

import numpy as np
import pandas as pd
from jinja2 import Environment, select_autoescape
from jinja2.runtime import Context

"""
This module takes the templated sentences from the train dataset and substitutes with a random landmark from our gazetteer.
Note that a template can only be used according to the MAX_USE parameter, substitution returns an empty string otherwise.
"""


MAX_USAGE = 15
START_MARK = "__LM_START__"
END_MARK = "__LM_END__"
SEED = 42  # same seed = same training file, so two training runs can be compared
# None = landmarks from all of Lebanon (more varied names, the dev/test sets are not only Hamra).
# Set an area name (e.g. "Hamra") to use only that area's landmarks.
LANDMARK_AREA = None
# The dev/test sets are Arabizi + English only, so names in Arabic script are left out.
# Set to True once we add Arabic-script sentences.
INCLUDE_ARABIC_SCRIPT = False
ARABIC = re.compile(r"[\u0600-\u06ff]")
templates = [
    "landmark", "restaurant", "direction", "area", "floor", "person", "day", "time", "thing",
    "category", "suffix",
]
file_directory = Path(__file__).parent
train_data_sentences_name = "ner_train_sentences.txt"
train_data_path = file_directory.joinpath(train_data_sentences_name)
# PW-35: synthetic templates (areas, people, days, two landmarks...), safe to commit
extra_templates_path = file_directory.joinpath("ner_extra_templates.txt")
landmarks_path = file_directory.joinpath("landmarks.csv")
template_usage_dict = {template: [] for template in templates}
# set static lists for some templates
template_usage_dict["direction"] = [
    "left",
    "right",
    "up",
    "down",
    "above",
    "below",
    "in front",
    "behind",
    "shmel",
    "shamal",
    "yamin",
    "fo2",
    "ta7et",
    "tahet",
    "fou2",
    "face à",
    "eddem",
    "wara",
]
template_usage_dict["area"] = [
    "bank",
    "taree2",
    "tareeq",
    "tareek",
    "street",
    "shere3",
    "area",
    "mant2a",
    "Hamra",
    "7amra",
    "jounieh",
    "Jounieh",
    "jdayde",
    "Jdeideh",
    "jounieh",
    "Jounieh",
    "Beirut",
    "beirut",
]
template_usage_dict["floor"] = list(range(10))

# PW-35: towns, districts and neighbourhoods are NOT landmarks (the dev/test sets tag them O).
# This list adds the common ones; every area name from landmarks.csv is added below.
template_usage_dict["area"] += [
    "Achrafieh", "Ashrafieh", "Gemmayze", "Mar Mikhael", "Badaro", "Verdun", "Ras Beirut",
    "Hamra", "Kantari", "Raouche", "Ain el Mreisseh", "Downtown", "Sodeco", "Sassine",
    "Furn el Chebbak", "Ain el Remmaneh", "Chiyah", "Ghobeiry", "Bourj Hammoud", "Dora",
    "Sin el Fil", "Dekwaneh", "Hazmieh", "Baabda", "Hadath", "Jdeideh", "Zalka", "Antelias",
    "Dbayeh", "Jal el Dib", "Naccache", "Rabieh", "Kaslik", "Jounieh", "Ghazir", "Zouk",
    "Jbeil", "Byblos", "Batroun", "Tripoli", "Zgharta", "Ehden", "Bcharre", "Koura", "Chekka",
    "Saida", "Sidon", "Sour", "Tyre", "Nabatieh", "Zahle", "Chtaura", "Baalbek", "Hermel",
    "Aley", "Bhamdoun", "Souk el Gharb", "Chouf", "Deir el Qamar", "Beiteddine", "Metn",
    "Broummana", "Beit Mery", "Bikfaya", "Keserwan", "Faraya", "Harissa", "Douma",
    "Tannourine", "Akkar", "Halba", "Bekaa", "Jezzine", "Damour", "Khaldeh", "Choueifat",
]

# PW-35: people, days, times and everyday things are NOT landmarks either
template_usage_dict["person"] = [
    "Ali", "Hassan", "Hussein", "Mohammad", "Ahmad", "Omar", "Karim", "Rami", "Fadi", "Ziad",
    "Georges", "Elie", "Charbel", "Joseph", "Michel", "Tony", "Marc", "Rabih", "Bilal", "Khaled",
    "Samir", "Walid", "Nabil", "Hadi", "Jad", "Sami", "Rayan", "Yara", "Lea", "Nour", "Rana",
    "Maya", "Layla", "Sara", "Rita", "Nadine", "Christelle", "Joelle", "Dana", "Hiba", "Zeina",
    "Mira", "Celine", "Farah", "Lina", "Rania", "Tala", "Maria", "Jana", "Yasmine",
    "mama", "baba", "teta", "jeddo", "khalto", "3ammo", "el boss", "el delivery guy",
]
template_usage_dict["day"] = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "monday", "friday", "saturday", "sunday", "tnein", "talata", "arba3a", "khamis",
    "jem3a", "sabt", "a7ad", "bukra", "ba3d bukra", "lyom", "embere7", "next week",
    "tomorrow", "tonight", "this weekend",
]
template_usage_dict["time"] = [
    "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "6:30", "7:15", "8 w nos",
    "3 w rob3", "noon", "el deher", "el 3asr", "el sobe7", "midnight",
]
template_usage_dict["thing"] = [
    "laptop", "headphones", "phone charger", "slides", "report", "presentation", "invoice",
    "notes", "assignment", "project", "code", "pull request", "dataset", "F1 score", "model",
    "GPU", "Wi-Fi", "router", "Excel sheet", "Google Drive link", "Zoom link", "CSV file",
    "Python script", "Git branch", "Instagram post", "Netflix account", "exam", "quiz",
]

# PW-35: kinds of place ("el monastery at X", "3and el pharmacy"), always O
template_usage_dict["category"] = [
    "monastery", "church", "mosque", "castle", "palace", "museum", "library", "market", "souk",
    "spring", "reserve", "beach", "park", "garden", "hotel", "restaurant", "cafe", "coffee shop",
    "mall", "university", "school", "hospital", "clinic", "pharmacy", "bank", "office", "barber",
    "salon", "gym", "bakery", "supermarket", "gas station", "dentist", "lecture hall", "gate",
    "bridge", "viewpoint", "trail", "harbor", "fortress", "temple", "ruins",
]
# words people add after a name that are not part of it ("X rooftop", "X ruins")
template_usage_dict["suffix"] = [
    "rooftop", "ruins", "cellars", "entrance", "parking", "gate", "branch", "terrace", "garden",
    "area", "side", "main entrance", "back door", "building", "lobby", "basement", "kitchen",
]

# these templates cannot have their items consumed!
nc_templates = ("direction", "area", "floor", "person", "day", "time", "thing", "category", "suffix")

landmarks_df = (
    pd.read_csv(landmarks_path)
    .fillna(
        # pandas probably didn't account for the type [None] to be a parameter but it works so whatever
        np.nan
    )
    .replace([np.nan], [None])  # type: ignore
)

regular_landmarks = landmarks_df[
    landmarks_df["category"].str.contains("restaurant") == False  # noqa: E712
]

restaurants_df = landmarks_df[landmarks_df["category"].str.contains("restaurant")]


NAME_COLUMNS = ["name", "name_en", "name_ar", "alt_name", "brand"]

# PW-35: a bare category word is not a landmark name ("ana 3and el pharmacy" is O in dev/test)
GENERIC_NAMES = {
    "pharmacy", "bank", "school", "church", "mosque", "restaurant", "cafe", "café", "coffee",
    "coffee shop", "supermarket", "market", "bakery", "hospital", "clinic", "hotel", "park",
    "parking", "gym", "salon", "atm", "shop", "store", "office", "station", "fuel", "garage",
    "kiosk", "snack", "dentist", "doctor", "university", "college", "library", "museum",
}


def get_all_landmarks_for_area(df: pd.DataFrame, landmark_area: str | None):
    """
    Every distinct way of writing the landmarks (English, Arabic, alternative names, brand),
    so the model also sees Arabic and local spellings, not only the English name.
    """
    names = set()
    for _, row in df.iterrows():
        if landmark_area is not None and row["area"] != landmark_area:
            continue
        for column in NAME_COLUMNS:
            for name in str(row.get(column) or "").split(";"):  # OSM lists names as "a;b"
                name = name.strip()
                if len(name) < 3 or START_MARK in name:
                    continue
                if ARABIC.search(name) and not INCLUDE_ARABIC_SCRIPT:
                    continue
                if name.lower() in GENERIC_NAMES:
                    continue
                names.add(name)
    return sorted(names)  # sorted, so the seeded shuffle gives the same result every time


def populate_template_dict(
    template_list: list, landmarks_in_area: list, max_usage=MAX_USAGE
):
    """
    This function assumes order doesn't matter in your list.
    Use with caution!!!


    Returns : T from a list of type list[T]
    """

    while len(template_list) < max_usage:
        random_landmark = pop_random_index(landmarks_in_area)
        template_list.append(random_landmark)


def pop_random_index(items: list):
    if not items:  # every landmark already used once: start again with a fresh copy
        items.extend(ALL_LANDMARKS)
    idx = random.randrange(len(items))
    items[idx], items[-1] = items[-1], items[idx]
    popped = items.pop()
    return popped


landmarks_for_area = get_all_landmarks_for_area(regular_landmarks, LANDMARK_AREA)

restaurants_in_area = get_all_landmarks_for_area(restaurants_df, LANDMARK_AREA)
ALL_LANDMARKS = landmarks_for_area + restaurants_in_area
template_usage_dict["landmark"] = landmarks_for_area
template_usage_dict["restaurant"] = restaurants_in_area

# every area name from landmarks.csv (all of Lebanon after export_landmarks), Latin script only
template_usage_dict["area"] = sorted(
    set(template_usage_dict["area"])
    | {
        a
        for a in landmarks_df["area"].dropna().astype(str)
        if len(a) >= 3 and not ARABIC.search(a)
    }
)


def template_lines():
    """Shahbaz's sentences, then the extra synthetic templates (comments skipped)."""
    with open(train_data_path, encoding="utf-8") as f:
        yield from f
    if extra_templates_path.exists():
        with open(extra_templates_path, encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("#"):
                    continue
                for kind in ("landmark", "restaurant"):
                    line = line.replace(
                        f"<<{kind}>>", f"{{{{ START_SENTINEL }}}}{{{{ {kind} }}}}{{{{ END_SENTINEL }}}}"
                    )
                yield line


class LandmarksProxyContext(Context):
    def __init__(
        self,
        environment,
        parent,
        name,
        blocks,
        template_dict: dict[str, list[str]],
        globals=None,
    ):
        super().__init__(environment, parent, name, blocks, globals=globals)
        self.template_dict = template_dict
        self.used = []

    def resolve_or_missing(self, key: str):
        if key == "START_SENTINEL":
            return START_MARK
        elif key == "END_SENTINEL":
            return END_MARK
        # 1. Check explicit local variables first (if any)
        if key in self.vars:
            return self.vars[key]
        if key in self.parent:
            return self.parent[key]

        # 2. Only runs when Jinja actually evaluates `{{ key }}` in this sentence
        if key in self.template_dict:
            if key in nc_templates:
                val = random.choice(self.template_dict[key])
            else:
                val = pop_random_index(self.template_dict[key])

            self.used.append((key, val))
            return val


def build_lazy_env(template_dict: dict[str, list[str]]) -> Environment:
    env = Environment(autoescape=select_autoescape(["html", "htm", "xml"]))

    def context_factory(environment, parent, name, blocks, globals=None):
        return LandmarksProxyContext(
            environment,
            parent,
            name,
            blocks,
            template_dict=template_dict,
            globals=globals,
        )  # type: ignore

    env.context_class = context_factory  # type: ignore
    return env


def first_string(s: str) -> str:
    result = ""
    for c in s:
        if c.isspace():
            break
        else:
            result += c

    return result


def tokenize(text: str) -> list[str]:
    # Keeps Arabizi digits/letters together while separating punctuation like ? ! , .
    return re.findall(r"\w+|[^\w\s]", text)


def render_and_label(rendered_with_markers: str) -> tuple[list[str], list[str]]:
    # Put spaces around the markers: "__LM_START__Barbar" would otherwise be ONE \w+ token,
    # the marker would be missed and the landmark labelled O.
    spaced = rendered_with_markers.replace(START_MARK, f" {START_MARK} ").replace(END_MARK, f" {END_MARK} ")
    raw_tokens = tokenize(spaced)
    tokens, tags = [], []
    in_entity = False
    is_first = False

    for tok in raw_tokens:
        if tok == START_MARK:
            in_entity = True
            is_first = True
        elif tok == END_MARK:
            in_entity = False
        else:
            tokens.append(tok)
            if in_entity:
                tags.append("B-LANDMARK" if is_first else "I-LANDMARK")
                is_first = False
            else:
                tags.append("O")

    return tokens, tags


def expand_templates():
    random.seed(SEED)
    environment = build_lazy_env(template_usage_dict)
    rows = []
    for line in template_lines():
        if not line.strip():
            continue
        if "{{" not in line:
            rows.append(render_and_label(line))
        # expands each template sentence to MAX_USAGE times
        else:
            for _ in range(MAX_USAGE):
                templ = environment.from_string(line)
                ctx = templ.new_context()  # Pass NO arguments here!
                rendered = "".join(templ.root_render_func(ctx))
                rows.append(render_and_label(rendered))

    # csv + json escape quotes and commas inside tokens correctly (the old writer did not),
    # and the header has no spaces, so pandas finds the "tokens" column
    with open(Path(file_directory, "ner_train_expanded.csv"), "w", encoding="utf-8", newline="") as f1:
        writer = csv.writer(f1)
        writer.writerow(["id", "tokens", "ner_tags"])
        for ind, (tokens, tags) in enumerate(rows):
            if tokens:
                writer.writerow([ind, json.dumps(tokens, ensure_ascii=False), json.dumps(tags)])
    print(f"Wrote {len(rows)} sentences ({len(ALL_LANDMARKS)} landmark names to choose from)")


if __name__ == "__main__":
    expand_templates()
