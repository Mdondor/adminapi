"""adminapi : API d'administration des conteneurs."""    # Description du module

from typing import Literal                                # Literal : n'accepter qu'une liste fermée de valeurs
from fastapi import Depends, FastAPI, HTTPException, Response  # Depends : dépendance ; HTTPException : erreur ; Response : 204
from pydantic import BaseModel, Field                     # BaseModel : décrire un corps JSON ; Field : ajouter des contraintes
from app import docker_client, netbox_client              # Modules d'appels à Docker et à NetBox
from app.securite import exiger_admin, exiger_lecture     # Dépendances d'authentification : lecture ou admin

app = FastAPI(title="adminapi")                           # Création de l'application ; le titre s'affiche dans /docs


# --- Corps attendu par POST /containers
Image = Literal["nginx:alpine", "redis:alpine", "httpd:alpine"]  # Liste blanche : seules ces trois images sont acceptées


class ConteneurACreer(BaseModel):                         # Forme du JSON attendu à la création
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$",  # Une minuscule, puis 1 à 30 minuscules, chiffres ou tirets
                      examples=["web2"])                  # Exemple affiché dans /docs
    image: Image                                          # Doit être l'une des trois images autorisées


@app.get("/health")                                       # Route GET /health, ouverte à tous
def health():                                             # Aucune dépendance : pas de token demandé
    return {"status": "ok"}                               # Réponse 200, sans appeler Docker


@app.get("/containers")                                   # Route GET /containers
def lister(role: str = Depends(exiger_lecture)):          # Token lecteur ou admin exigé ; sinon 401
    return docker_client.lister()                         # Liste des conteneurs gérés, au format du contrat


@app.get("/containers/{id}")                              # Route GET /containers/{id}
def detail(id: str, role: str = Depends(exiger_lecture)): # Token lecteur ou admin exigé ; sinon 401
    return docker_client.lire(id)                         # Conteneur géré, ou 404 s'il est inconnu ou non géré


@app.post("/containers", status_code=201)                 # Route POST /containers ; code 201 en cas de succès
def creer(demande: ConteneurACreer,                       # Corps validé par le modèle ; sinon 422
          role: str = Depends(exiger_admin)):             # Token admin exigé
    conteneur = docker_client.creer(demande.name, demande.image)  # 1. Création et démarrage dans Docker
    try:                                                  # 2. Déclaration dans NetBox, protégée
        netbox_client.creer_vm(conteneur["name"])         # Fiche du même nom, au statut active
    except HTTPException:                                 # NetBox a échoué : il n'y a pas de transaction entre les deux API
        docker_client.supprimer(conteneur["id"])          # Choix de COMPENSER : on défait la création dans Docker
        raise                                             # Puis on renvoie l'erreur 502 au client
    return conteneur                                      # Conteneur créé et inventorié, au format du contrat


@app.post("/containers/{id}/stop")                        # Route POST /containers/{id}/stop
def arreter(id: str, role: str = Depends(exiger_admin)):  # Token admin exigé
    conteneur = docker_client.arreter(id)                 # Arrêt dans Docker ; 409 s'il l'était déjà, 404 s'il n'est pas géré
    netbox_client.changer_statut(conteneur["name"], "offline")  # Fiche NetBox en offline ; en cas d'échec, 502 signalé
    return conteneur                                      # Conteneur arrêté, au format du contrat


@app.post("/containers/{id}/start")                       # Route POST /containers/{id}/start
def demarrer(id: str, role: str = Depends(exiger_admin)): # Token admin exigé
    conteneur = docker_client.demarrer(id)                # Démarrage dans Docker ; 409 s'il l'était déjà, 404 s'il n'est pas géré
    netbox_client.changer_statut(conteneur["name"], "active")   # Fiche NetBox en active ; en cas d'échec, 502 signalé
    return conteneur                                      # Conteneur démarré, au format du contrat


@app.delete("/containers/{id}", status_code=204)          # Route DELETE /containers/{id} ; code 204 en cas de succès
def supprimer(id: str, role: str = Depends(exiger_admin)):  # Token admin exigé
    conteneur = docker_client.lire(id)                    # Lecture du conteneur : son nom sert à retrouver la fiche ; 404 s'il n'est pas géré
    docker_client.supprimer(conteneur["id"])              # Suppression dans Docker, même s'il tourne
    netbox_client.supprimer_vm(conteneur["name"])         # Suppression de la fiche NetBox ; en cas d'échec, 502 signalé
    return Response(status_code=204)                      # Réponse 204, sans aucun corps
