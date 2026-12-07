# pull official base image
FROM python:3.14.9-trixie

# set work directory
WORKDIR /usr/src/app

# set environment variables
ENV PIP_DISABLE_PIP_VERSION_CHECK 1
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

# install GDAL (GeoDjango needs it to work with map data)
RUN apt-get update && apt-get install -y --no-install-recommends gdal-bin libgdal-dev && rm -rf /var/lib/apt/lists/*

# install dependencies
RUN pip install --upgrade pip
COPY ./requirements.txt .
RUN pip install -r requirements.txt

# copy project
COPY . .

# collect static files so the app can serve them with DEBUG off (WhiteNoise)
RUN SECRET_KEY=build-only python manage.py collectstatic --noinput

# run as a non-root user
RUN useradd --create-home --uid 1000 wen && chown -R wen:wen /usr/src/app
USER wen

EXPOSE 8000

# production server; docker-compose overrides this with runserver for development
CMD ["gunicorn", "wen_project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]
