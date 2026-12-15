"""adminapi : API d'administration des conteneurs."""    # Description du module

from typing import Literal                                # Literal : n'accepter qu'une liste fermée de valeurs
from fastapi import Depends, FastAPI, HTTPException, Response  # Depends : dépendance ; HTTPException : erreur ; Response : 204
from fastapi.responses import PlainTextResponse           # Réponse en text/plain, pour /metrics
from pydantic import BaseModel, Field                     # BaseModel : décrire un JSON ; Field : ajouter des contraintes
from app import docker_client, netbox_client              # Modules d'appels à Docker et à NetBox
from app.securite import exiger_admin, exiger_lecture, exiger_secret_webhook  # Dépendances : lecture, admin, secret du webhook

app = FastAPI(title="adminapi",                           # Titre affiché dans /docs
              description="API d'administration des conteneurs Docker étiquetés adminapi.managed=true, "
                          "inventoriés dans NetBox.")    # Description affichée en tête de /docs


# --- Codes d'erreur documentés dans /docs (paramètre responses=)
ERREUR_401 = {401: {"description": "Token absent ou inconnu"}}
ERREUR_403 = {403: {"description": "Token valide mais rôle insuffisant (admin requis)"}}
ERREUR_404 = {404: {"description": "Conteneur inconnu ou non géré par l'API"}}
ERREUR_409 = {409: {"description": "Conflit avec l'état actuel (nom pris, déjà arrêté ou déjà démarré)"}}
ERREUR_502 = {502: {"description": "Docker ou NetBox injoignable ou en erreur"}}


# --- Formes des données
Image = Literal["nginx:alpine", "redis:alpine", "httpd:alpine"]  # Liste blanche : seules ces trois images sont acceptées


class ConteneurACreer(BaseModel):                         # Corps attendu par POST /containers
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$",  # Une minuscule, puis 1 à 30 minuscules, chiffres ou tirets
                      examples=["web2"])                  # Exemple affiché dans /docs
    image: Image                                          # Doit être l'une des trois images autorisées


class Conteneur(BaseModel):                               # Représentation d'un conteneur renvoyée par l'API
    id: str                                               # Identifiant Docker complet
    name: str                                             # Nom, sans le "/" de Docker
    image: str                                            # Image du conteneur
    state: str                                            # État : running, exited, created...


class Alerte(BaseModel):                                  # Corps attendu par POST /webhooks/alerts
    alert: Literal["container_down"]                      # Liste blanche des types d'alerte connus ; sinon 422
    container: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")  # Même motif que les noms de conteneurs ; sinon 422


# --- Counter des remédiations, en mémoire : repart de zéro au redémarrage de l'API, comme tout counter
remediations = 0


# --- Counter des requêtes servies, par méthode et code de statut (peu de valeurs : pas d'explosion de cardinalité)
requetes = {}                                             # Clé (méthode, code) -> nombre de requêtes


@app.middleware("http")                                   # Fonction exécutée autour de chaque requête reçue
async def compter_requetes(request, call_next):          # request : la requête ; call_next : exécute la route
    reponse = await call_next(request)                    # La route traite la requête et produit sa réponse
    cle = (request.method, reponse.status_code)           # Méthode et code, jamais le chemin (il contient des identifiants)
    requetes[cle] = requetes.get(cle, 0) + 1              # Incrément du compteur de cette combinaison
    return reponse                                        # Réponse renvoyée telle quelle au client


# --- Supervision
@app.get("/health", tags=["supervision"],                 # Route ouverte à tous
         summary="Vérifie que l'API répond")              # Titre de l'opération dans /docs
def health():                                             # Aucune dépendance : pas de token demandé
    return {"status": "ok"}                               # Réponse 200, sans appeler Docker


@app.get("/metrics", tags=["supervision"],                # Route ouverte, lue par Prometheus
         summary="Métriques au format Prometheus",        # Titre de l'opération dans /docs
         response_class=PlainTextResponse)                # Réponse en text/plain, pas en JSON
def metriques():                                          # Aucune dépendance : pas de token demandé
    etats = {"running": 0, "exited": 0}                   # Les deux états toujours présents, même à 0
    for conteneur in docker_client.lister():              # Gauge calculée à chaque relevé, à partir de l'état réel
        etats[conteneur["state"]] = etats.get(conteneur["state"], 0) + 1  # Comptage par état
    lignes = [                                            # Format d'exposition Prometheus, une métrique par ligne
        "# HELP adminapi_containers Nombre de conteneurs gérés, par état.",
        "# TYPE adminapi_containers gauge",
        *[f'adminapi_containers{{state="{etat}"}} {n}' for etat, n in sorted(etats.items())],  # Accolades doublées dans la f-string
        "# HELP adminapi_remediations_total Redémarrages déclenchés par une alerte.",
        "# TYPE adminapi_remediations_total counter",
        f"adminapi_remediations_total {remediations}",
        "# HELP adminapi_requests_total Requêtes HTTP servies, par méthode et code de statut.",
        "# TYPE adminapi_requests_total counter",
        *[f'adminapi_requests_total{{method="{m}",status="{s}"}} {n}' for (m, s), n in sorted(requetes.items())],
    ]
    return "\n".join(lignes) + "\n"                       # Texte final, terminé par un saut de ligne


# --- Lecture
@app.get("/containers", tags=["conteneurs"],
         summary="Liste les conteneurs gérés",
         response_model=list[Conteneur],                  # Forme de la réponse, affichée dans /docs
         responses=ERREUR_401 | ERREUR_502)               # Codes d'erreur possibles
def lister(role: str = Depends(exiger_lecture)):          # Token lecteur ou admin exigé ; sinon 401
    return docker_client.lister()                         # Liste des conteneurs gérés, au format du contrat


@app.get("/containers/{id}", tags=["conteneurs"],
         summary="Détail d'un conteneur géré",
         response_model=Conteneur,
         responses=ERREUR_401 | ERREUR_404 | ERREUR_502)
def detail(id: str, role: str = Depends(exiger_lecture)): # Token lecteur ou admin exigé ; sinon 401
    return docker_client.lire(id)                         # Conteneur géré, ou 404 s'il est inconnu ou non géré


# --- Écriture
@app.post("/containers", status_code=201, tags=["conteneurs"],
          summary="Crée et démarre un conteneur",
          response_model=Conteneur,
          responses=ERREUR_401 | ERREUR_403 | ERREUR_409 | ERREUR_502)
def creer(demande: ConteneurACreer,                       # Corps validé par le modèle ; sinon 422
          role: str = Depends(exiger_admin)):             # Token admin exigé
    conteneur = docker_client.creer(demande.name, demande.image)  # 1. Création et démarrage dans Docker
    try:                                                  # 2. Déclaration dans NetBox, protégée
        netbox_client.creer_vm(conteneur["name"])         # Fiche du même nom, au statut active
    except HTTPException:                                 # NetBox a échoué : il n'y a pas de transaction entre les deux API
        docker_client.supprimer(conteneur["id"])          # Choix de COMPENSER : on défait la création dans Docker
        raise                                             # Puis on renvoie l'erreur 502 au client
    return conteneur                                      # Conteneur créé et inventorié, au format du contrat


@app.post("/containers/{id}/stop", tags=["conteneurs"],
          summary="Arrête un conteneur géré",
          response_model=Conteneur,
          responses=ERREUR_401 | ERREUR_403 | ERREUR_404 | ERREUR_409 | ERREUR_502)
def arreter(id: str, role: str = Depends(exiger_admin)):  # Token admin exigé
    conteneur = docker_client.arreter(id)                 # Arrêt dans Docker ; 409 s'il l'était déjà, 404 s'il n'est pas géré
    netbox_client.changer_statut(conteneur["name"], "offline")  # Fiche NetBox en offline ; en cas d'échec, 502 signalé
    return conteneur                                      # Conteneur arrêté, au format du contrat


@app.post("/containers/{id}/start", tags=["conteneurs"],
          summary="Démarre un conteneur géré",
          response_model=Conteneur,
          responses=ERREUR_401 | ERREUR_403 | ERREUR_404 | ERREUR_409 | ERREUR_502)
def demarrer(id: str, role: str = Depends(exiger_admin)): # Token admin exigé
    conteneur = docker_client.demarrer(id)                # Démarrage dans Docker ; 409 s'il l'était déjà, 404 s'il n'est pas géré
    netbox_client.changer_statut(conteneur["name"], "active")   # Fiche NetBox en active ; en cas d'échec, 502 signalé
    return conteneur                                      # Conteneur démarré, au format du contrat


@app.delete("/containers/{id}", status_code=204, tags=["conteneurs"],
            summary="Supprime un conteneur géré, même s'il tourne",
            responses=ERREUR_401 | ERREUR_403 | ERREUR_404 | ERREUR_502)
def supprimer(id: str, role: str = Depends(exiger_admin)):  # Token admin exigé
    conteneur = docker_client.lire(id)                    # Lecture du conteneur : son nom sert à retrouver la fiche ; 404 s'il n'est pas géré
    docker_client.supprimer(conteneur["id"])              # Suppression dans Docker, même s'il tourne
    netbox_client.supprimer_vm(conteneur["name"])         # Suppression de la fiche NetBox ; en cas d'échec, 502 signalé
    return Response(status_code=204)                      # Réponse 204, sans aucun corps


# --- Webhook
@app.post("/webhooks/alerts", status_code=202, tags=["webhooks"],
          summary="Reçoit une alerte et redémarre le conteneur tombé",
          responses={401: {"description": "Secret de webhook absent ou faux"}} | ERREUR_404 | ERREUR_502)
def recevoir_alerte(alerte: Alerte,                       # Corps validé par le modèle
                    secret: None = Depends(exiger_secret_webhook)):  # Secret du webhook exigé ; sinon 401
    global remediations                                   # On modifie le counter défini au niveau du module
    conteneur = docker_client.lire(alerte.container)      # 404 si le conteneur est inconnu ou non géré : la règle du label s'applique
    if conteneur["state"] == "running":                   # Alerte en double, ou conteneur déjà reparti
        return {"status": "ignoree", "container": conteneur["name"]}  # Idempotence : rien à faire, le counter ne bouge pas
    try:                                                  # Redémarrage protégé
        docker_client.demarrer(conteneur["id"])           # Redémarre le conteneur arrêté
    except HTTPException as erreur:                       # Erreur pendant le redémarrage
        if erreur.status_code != 409:                     # Toute erreur autre que "déjà démarré" remonte au client
            raise                                         # Renvoi de l'erreur (502, 404...)
        return {"status": "ignoree", "container": conteneur["name"]}  # 409 : reparti entre-temps, rien à faire
    remediations += 1                                     # Redémarrage réellement effectué : on le compte
    netbox_client.changer_statut(conteneur["name"], "active")  # Fiche NetBox remise en active
    return {"status": "remediee", "container": conteneur["name"]}  # Conteneur redémarré
