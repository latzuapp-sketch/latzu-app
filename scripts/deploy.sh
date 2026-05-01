#!/bin/bash
set -e

PROJECT="calm-photon-475200-b4"
REGION="us-central1"
IMAGE="us-central1-docker.pkg.dev/$PROJECT/latzu/api:latest"

# Habilitar APIs necesarias
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com --project "$PROJECT"

# Crear repositorio si no existe
gcloud artifacts repositories describe latzu --location="$REGION" --project="$PROJECT" 2>/dev/null || \
  gcloud artifacts repositories create latzu \
    --repository-format=docker \
    --location="$REGION" \
    --project="$PROJECT"

# Build de la imagen en la nube
echo "Building image..."
gcloud builds submit . --tag "$IMAGE" --project "$PROJECT"

# Convertir .env a YAML para evitar problemas con URLs y comas
python3 -c "
lines = []
for line in open('.env'):
    line = line.strip()
    if not line or line.startswith('#'):
        continue
    key, _, val = line.partition('=')
    lines.append(f'{key}: \"{val}\"')
print('\n'.join(lines))
" > /tmp/latzu-env.yaml

echo "Deploying to Cloud Run..."
gcloud run deploy latzu-api \
  --image "$IMAGE" \
  --region "$REGION" \
  --platform managed \
  --allow-unauthenticated \
  --port 8080 \
  --memory 1Gi \
  --cpu 1 \
  --timeout 300 \
  --env-vars-file /tmp/latzu-env.yaml \
  --project "$PROJECT"

rm /tmp/latzu-env.yaml
echo "Done!"
