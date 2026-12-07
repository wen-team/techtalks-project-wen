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
# used to disambiguate between names in franchises that are in different locations, also prevents duplicates if chosen randomly.
LANDMARK_AREA = "Hamra"
templates = ["landmark", "restaurant", "direction", "area", "floor"]
file_directory = Path(__file__).parent
train_data_sentences_name = "ner_train_sentences.txt"
train_data_path = file_directory.joinpath(train_data_sentences_name)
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

# these templates cannot have their items consumed!
nc_templates = ("direction", "area", "floor")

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


def get_all_landmarks_for_area(df: pd.DataFrame, landmark_area: str):
    landmarks_in_area = []
    for _, row in df.iterrows():
        area = row["area"]
        if area != landmark_area:
            continue
        name_en = row["name_en"]
        name = row["name"]
        landmarks_in_area.append(name_en or name)
    return landmarks_in_area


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
    idx = random.randrange(len(items))
    items[idx], items[-1] = items[-1], items[idx]
    popped = items.pop()
    return popped


landmarks_for_area = get_all_landmarks_for_area(regular_landmarks, LANDMARK_AREA)

restaurants_in_area = get_all_landmarks_for_area(restaurants_df, LANDMARK_AREA)
template_usage_dict["landmark"] = landmarks_for_area
template_usage_dict["restaurant"] = restaurants_in_area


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
    raw_tokens = tokenize(rendered_with_markers)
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


def stringify_list_to_row(_list: list):
    last = len(_list) - 1
    result = '"['
    for ind, item in enumerate(_list):
        result += f'""{item}""'
        if ind != last:
            result += ","
    result += ']"'
    return result


def expand_templates():
    ind = 0
    environment = build_lazy_env(template_usage_dict)
    with (
        open(train_data_path, "r") as f,
        open(Path(file_directory, "ner_train_expanded.csv"), "w") as f1,
    ):
        f1.write("id, tokens, ner_tags\n")
        for line in f:
            if not line:
                continue
            if "{{" not in line:
                labeled = render_and_label(line)
                f1.write(
                    f"{ind},{stringify_list_to_row(labeled[0])},{stringify_list_to_row(labeled[1])}\n"
                )
                ind += 1
            # expands each template sentence to MAX_USAGE times
            else:
                for _ in range(MAX_USAGE):
                    templ = environment.from_string(line)
                    ctx = templ.new_context()  # Pass NO arguments here!
                    rendered = "".join(templ.root_render_func(ctx))
                    labeled = render_and_label(rendered)
                    f1.write(
                        f"{ind},{stringify_list_to_row(labeled[0])},{stringify_list_to_row(labeled[1])}\n"
                    )
                    ind += 1


expand_templates()
