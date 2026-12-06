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


## Running the Trainer

In order to fine tune ```mdberta```, a helper script is supplied at ```nlp_train.py```.

## Calling from API

In order to call the NER model from an external API or service, please setup the ```LandmarkNERPredictor``` class and call its ```predict``` method.

Keep in mind that:
- This class should not be regenerated on every request, so you need to set up some persistence mechanism in order to keep the model inference engine running on server start, **not** on request.
- Inference might take a long time even if the model is relatively lightweight. Do not depend on the model's speed and implement a task or queue system to wait for the result.