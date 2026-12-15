cd django-backend

echo "------ Starting APP ------"

# Run application
./manage.py collectstatic --noinput --traceback --verbosity 3 && exec gunicorn --no-control-socket --bind 0.0.0.0:8080 fecfiler.wsgi -w $GUNICORN_WORKERS --threads=$GUNICORN_THREADS

