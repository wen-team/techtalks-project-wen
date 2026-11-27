import os
from rapidfuzz import fuzz, process
import pandas as pd
import pathlib
import re
import requests

from techtalks_project_wen.wen_nlp.nlp import Entity, tag_lang


def extract_landmarks_basic(entities: list[Entity], candidates: pd.Series[str], threshold=0.8) -> list[Entity]:
    """
    extracts landmark entities that match (fuzzy) the landmarks provided, assuming the landmark is one word only
    NER will be used later to extract full entities later.

    :return results:
    """

    token_results = []
    for entity in entities:
        candidate = process.extractOne(
            entity.text, candidates, scorer=fuzz.token_sort_ratio)
        if (candidate[1] >= (threshold * 100)):
            entity.text = candidate[0]
            token_results.append(entity)
    return token_results


def photon_api_test(query: str, lon: float, lat: float):

    r = requests.get(f"{os.environ.get("PHOTON_API_URL")}",
                     headers={
                         "User-Agent": "wen-app/alpha",
                         "Accept": "application/json",
    }, params={
                         "q": query,
                         "lat": lat,
                         "lon": lon
    })
    r_text = r.text
    try:
        r_json = r.json()
        return r_json
    except requests.exceptions.JSONDecodeError:
        return r_text


def tokenize_simple(s: str):
    out = []
    for m in re.finditer(r"\w+", s):
        t = m.group(0)
        out.append(Entity(t, m.start(), m.end(),
                          (t).lower(), tag_lang(t)))
    return out


script_path = pathlib.Path(__file__).parent
landmarks = pd.read_csv(f"{script_path}/landmarks.csv")
# 1012 records with no arabic name
landmarks_no_ar = landmarks[landmarks["name_ar"].isna(
) & landmarks["name_en"].notna()]
# 674 records with only arabic names
landmarks_no_en = landmarks[landmarks["name_en"].isna(
) & landmarks["name_ar"].notna()]
landmarks_name_only = landmarks[landmarks["name_ar"].isna(
) & landmarks["name_en"].isna()]
# 111 records with names that do not contain multiple words
simple_landmark_names = landmarks_name_only[landmarks_name_only["name"].str.count(
    " ") < 1]["name"]
# landmarks_ar_names


def main():
    # note that the main landmark Medco is also ambiguous, need to resolve by the one closest to user.
    AREAS = {
        "Hamra": (33.8963, 35.4823),
        "Jdeideh": (33.8921, 35.5606),
        "Jounieh": (33.9808, 35.6178),
    }
    location_bias = AREAS["Hamra"]
    test_directions = "7ad m7atet medco, e5er el shere3, 1st floor"
    entities = tokenize_simple(test_directions)
    extracted_landmarks = extract_landmarks_basic(
        entities, landmarks["name"].str.lower())
    # test just one landmark for now
    print(photon_api_test(
        extracted_landmarks[0].text, lon=location_bias[1], lat=location_bias[0]))

    # for _, x in landmarks_name_only.iterrows():
    #     res = x.get("name")
    #     if not res:
    #         continue
    #     if re.match(ARABIC_RE, res):
    #         print(transliterate_to_english(res), res)
    # print(simple_landmark_names.shape[0])


main()
