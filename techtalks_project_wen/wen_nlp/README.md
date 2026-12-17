# NLP Pipeline

## Overview
- This pipeline is optimized for MSA (standard) arabic and code-switched arabizi with french and english.
- Most people use either MSA or arabizi with English, but French will be included if time allows.
- Dev and test datasets are pre-annotated with Gemini, need to validate manually later.

## Pip Requirements

Please try to install them from the ```requirements.txt``` (which contains pinned versions) supplied in the root directory of the ```wen_nlp``` folder.
If you still cannot do that, please run the following pip command as a fallback:

```pip install transformers datasets torchvision "sentencepiece<0.2.3" pandas Jinja2```



## Data Preparation

- Test and dev csvs are tracked in git on ~250 records each. None of them contain private info.
- The train data,however, uses real data from social media and private conversations which is why it is ignored.

## Generating Annotated Train Data

- In order to generate the train dataset, you need the ```ner_train_sentences.txt`` file (gitignored) which contains about 400 real arabizi sentences and 80 templates.
- Run ```nlp_train_data.py``` to generate the train data which should be called ```ner_train_expanded.csv```.
- After you have ```ner_dev.csv```, ```ner_test.csv```, and ```ner_train_expanded.csv```, the model is ready to be fine tuned and the data is sufficient.


## More landmark names for the train data

`nlp_train_data.py` fills the templates with names from `landmarks.csv`. To use every landmark in Lebanon (PW-24) instead of the old 2,047:

```
python manage.py import_osm
python manage.py export_landmarks      # rewrites wen_nlp/landmarks.csv
python wen_nlp/nlp_train_data.py       # rewrites ner_train_expanded.csv
```

The generator now uses every Latin-script spelling of each landmark (name, English name, alt names, brand) from all areas, writes a proper CSV (`id,tokens,ner_tags`, quotes escaped) and is seeded, so the same input gives the same file. Arabic-script names are off (`INCLUDE_ARABIC_SCRIPT`) because dev/test have none yet.

## Running the Trainer

In order to fine tune ```mdberta```, a helper script is supplied at ```nlp_train.py```:

```
python nlp_train.py                                   # lr 3e-5, up to 10 epochs, early stopping
python nlp_train.py --lr 5e-5 --output ./run-lr5e-5   # try another learning rate
```

- Scores are **entity-level** (`ner_metrics.py`): a landmark counts only when the whole name is found. `exact_match` = sentences where every landmark was found and nothing else.
- The best epoch on dev is kept (early stopping after 3 epochs without gain), with a 10% learning-rate warmup.
- After training, `errors_dev.csv` and `errors_test.csv` in the output folder list every sentence the model got wrong: use them to decide what data to add.
- Test scores are saved to `best_model/test_metrics.json`.

## Calling from API

In order to call the NER model from an external API or service, please setup the ```LandmarkNERPredictor``` class and call its ```predict``` method.

Keep in mind that:
- This class should not be regenerated on every request, so you need to set up some persistence mechanism in order to keep the model inference engine running on server start, **not** on request.
- Inference might take a long time even if the model is relatively lightweight. Do not depend on the model's speed and implement a task or queue system to wait for the result.
## Small model for the server (ONNX + int8)

The server has 8 GB of RAM, so the service should not load the 1.1 GB fp32 PyTorch model.

```
pip install onnx onnxruntime onnxscript
python onnx_export.py --model C:\wen-ner\v3\best_model --output C:\wen-ner\onnx
```

It exports the model to ONNX, quantizes the embedding table to 8 bits (1.1 GB -> 536 MB, same F1; `--all-weights` gives 338 MB but test F1 0.904 -> 0.868), checks the ONNX file gives the same logits as PyTorch, and prints size, entity F1, exact match and speed for PyTorch vs int8 on dev and test. Ship the int8 model only if its F1 is as good.

On the server, `OnnxLandmarkNERPredictor(folder)` (`ner_inference_onnx.py`) returns exactly what `LandmarkNERPredictor.predict()` returns, but needs only `onnxruntime`, `tokenizers` and `numpy` (no torch, no transformers), so the service image drops torch too. The folder needs `model_int8.onnx`, `tokenizer.json` and `labels.json`.

## Running the real model in the app

1. Put the ONNX model (the output of `onnx_export.py`: `model_int8.onnx`, `tokenizer.json`, `labels.json`) in `techtalks_project_wen/models/landmark-ner/` (git ignores it).
2. In `.env.dev`: `WEN_SERVICE_BACKEND=db` and `WEN_NLP_BACKEND=http`.
3. `docker compose --env-file .env.dev --profile nlp up -d --build`

The `nlp` service loads the model once at start (`GET /health` answers when it is ready). Its image has only the ONNX runtime, no torch. For each description, the backend runs NER, matches the whole text against the landmarks, and looks up any landmark name the NER found but the full-text match missed with `rank_landmarks` (name, category, the area written anywhere in the text, distance): `DbLandmarkResolver.resolve_mention`.
