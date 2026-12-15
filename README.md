# adminapi

Micro-API d'administration qui pilote les conteneurs Docker d'une machine et tient leur
inventaire à jour dans NetBox. Elle ne voit et ne touche **que** les conteneurs étiquetés
`adminapi.managed=true` : tous les autres sont, pour elle, inexistants.

## Ce que fait l'API

| Méthode | Route | Rôle | Accès |
|---|---|---|---|
| `GET` | `/health` | vérifie que l'API répond | ouvert |
| `GET` | `/metrics` | métriques au format Prometheus | ouvert |
| `GET` | `/containers` | liste les conteneurs gérés | lecteur ou admin |
| `GET` | `/containers/{id}` | détail d'un conteneur géré | lecteur ou admin |
| `POST` | `/containers` | crée et démarre un conteneur | admin |
| `POST` | `/containers/{id}/stop` | arrête un conteneur | admin |
| `POST` | `/containers/{id}/start` | démarre un conteneur | admin |
| `DELETE` | `/containers/{id}` | supprime un conteneur, même s'il tourne | admin |
| `POST` | `/webhooks/alerts` | reçoit une alerte et redémarre le conteneur tombé | secret du webhook |

Un conteneur est toujours représenté ainsi :

```json
{ "id": "<64 caractères>", "name": "web1", "image": "nginx:alpine", "state": "running" }
```

La documentation interactive complète (résumés, codes d'erreur, schémas) est générée sur
http://127.0.0.1:8000/docs.

## Architecture

```
adminapi/
├── app/
│   ├── main.py            routes, modèles pydantic, /metrics
│   ├── docker_client.py   tous les appels à l'API Docker Engine (et la règle du label)
│   ├── netbox_client.py   tous les appels à l'API NetBox (fiches des conteneurs)
│   └── securite.py        tokens lecteur/admin et secret du webhook
├── Dockerfile
├── docker-compose.yml     API Docker (proxy), NetBox et ses dépendances, l'API
├── .env.example           les variables attendues, sans valeur
└── verifier.py            vérificateur du contrat
```

Chaque conteneur créé par l'API est déclaré dans NetBox comme machine virtuelle du cluster
`docker-local` : statut `active` au démarrage, `offline` à l'arrêt, fiche supprimée avec le
conteneur.

## Lancer le projet

### 1. Prérequis

Docker avec Docker Compose, Python 3.12, et les trois images autorisées :

```bash
docker pull nginx:alpine && docker pull redis:alpine && docker pull httpd:alpine
```

### 2. Configuration

```bash
cp .env.example .env
```

Puis remplir le `.env` (il n'est jamais versionné) :

| Variable | Contenu |
|---|---|
| `DOCKER_API_URL` | adresse de l'API Docker, `http://127.0.0.1:2375` en local |
| `NETBOX_URL` | adresse de NetBox, `http://127.0.0.1:8080` en local |
| `NETBOX_TOKEN` | token NetBox, de la forme `nbt_<clé>.<token>` |
| `API_TOKEN_ADMIN` | token du rôle admin |
| `API_TOKEN_READER` | token du rôle lecteur |
| `WEBHOOK_SECRET` | secret partagé avec l'émetteur d'alertes |

Les trois secrets de l'API se génèrent, ils ne s'inventent pas (une valeur différente pour chacun) :

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Dans le conteneur, le compose remplace les adresses par les noms de service
(`http://docker-api:2375`, `http://netbox:8080`).

### 3. Démarrer

```bash
docker compose up -d          # API Docker, NetBox (2 à 5 min au premier démarrage), l'API
docker compose ps             # netbox doit être "healthy", api "Up"
```

NetBox doit contenir le cluster `docker-local` (type de cluster `Docker`), créé une fois par
son API ou son interface (http://127.0.0.1:8080).

### Développer en local

L'API conteneurisée et uvicorn utilisent tous les deux le port 8000 : un seul à la fois.

```bash
docker compose stop api
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --env-file .env
```

Après une modification, revenir au conteneur : `docker compose up -d --build api`.

## Tester

### Le vérificateur

```bash
set -a; source .env; set +a
python verifier.py                    # tous les blocs
python verifier.py lecture ecriture   # certains blocs seulement
```

Blocs : `lecture`, `ecriture`, `authentification`, `netbox`, `webhook`, `metriques`.

### À la main

```bash
set -a; source .env; set +a
A=http://127.0.0.1:8000

# Créer un conteneur (admin)
curl -i -X POST $A/containers \
     -H "Authorization: Bearer $API_TOKEN_ADMIN" -H "Content-Type: application/json" \
     -d '{"name": "web2", "image": "nginx:alpine"}'

# Lister (lecteur)
curl -s $A/containers -H "Authorization: Bearer $API_TOKEN_READER"

# Envoyer une alerte comme le ferait la supervision
curl -i -X POST $A/webhooks/alerts \
     -H "X-Webhook-Secret: $WEBHOOK_SECRET" -H "Content-Type: application/json" \
     -d '{"alert": "container_down", "container": "web2"}'

# Les métriques
curl -s $A/metrics
```

### L'auto-remédiation en direct

```bash
python surveillant.py      # dans un second terminal : surveille Docker toutes les 5 s
docker stop web2           # le conteneur repart tout seul en moins de 10 secondes
```

## Choix de conception

- **Périmètre** : la règle du label est vérifiée avant toute action, par une seule fonction
  (`docker_client.lire`). Un conteneur non géré répond 404, comme un conteneur inconnu.
- **Validation** : le nom suit le motif `^[a-z][a-z0-9-]{1,30}$` et l'image une liste blanche
  de trois valeurs. Tout le reste est refusé en 422. Aucun appel au shell : l'API Docker est
  appelée directement.
- **Authentification** : deux tokens, deux rôles. Sans token valide, 401 ; token lecteur sur
  une écriture, 403. Comparaison en temps constant (`secrets.compare_digest`).
- **Pannes en amont** : si Docker ou NetBox ne répond pas, l'API renvoie **502** (un service
  dont elle dépend a échoué), et non 500.
- **Cohérence Docker / NetBox** : à la création, si NetBox échoue, le conteneur est supprimé
  (compensation) et l'API répond 502. À l'arrêt et au démarrage, l'écart est signalé par un
  502 et corrigé au changement d'état suivant (une fiche absente est recréée).
- **Webhook idempotent** : une alerte sur un conteneur qui tourne déjà répond 202 sans rien
  faire. L'émetteur ne connaît que son secret, distinct des tokens de l'API.
- **Métriques** : `adminapi_containers{state}` (gauge, recalculée à chaque relevé),
  `adminapi_remediations_total` (counter), `adminapi_requests_total{method, status}`
  (counter, sans le chemin pour éviter l'explosion de cardinalité).
