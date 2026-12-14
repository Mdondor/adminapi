"""Appels à l'API NetBox : la fiche d'inventaire de chaque conteneur géré."""  # Rôle du module

import os                                                 # Lecture des variables d'environnement
import requests                                           # Appels HTTP vers l'API NetBox
from fastapi import HTTPException                         # Erreurs HTTP propres renvoyées au client de l'API

NETBOX = os.environ.get("NETBOX_URL", "http://127.0.0.1:8080")  # Adresse de NetBox, lue dans l'environnement
JETON = os.environ["NETBOX_TOKEN"]                        # Token NetBox, sans valeur par défaut : c'est un secret
TIMEOUT = 10                                              # Délai maximum d'un appel à NetBox, en secondes
CLUSTER = "docker-local"                                  # Cluster NetBox qui regroupe les conteneurs gérés
N = f"{NETBOX}/api/virtualization"                        # Préfixe commun des URL de virtualisation

session = requests.Session()                              # Connexion réutilisée pour tous les appels à NetBox
session.headers.update({                                  # En-têtes envoyés automatiquement à chaque requête
    "Authorization": f"Bearer {JETON}",                   # Authentification par token
    "Accept": "application/json",                         # Réponses demandées au format JSON
})


def appeler(methode, url, **options):                     # Point de passage unique de tous les appels à NetBox
    options.setdefault("timeout", TIMEOUT)                # Timeout par défaut si l'appelant n'en précise pas
    try:                                                  # Appel protégé contre les pannes réseau
        r = session.request(methode, url, **options)      # Requête HTTP vers NetBox
    except (requests.ConnectionError, requests.Timeout):  # NetBox injoignable ou trop lent
        raise HTTPException(status_code=502, detail="NetBox injoignable")  # 502 : c'est l'amont qui a échoué
    if r.status_code >= 400:                              # NetBox a refusé la requête (token, données, panne)
        raise HTTPException(status_code=502, detail=f"NetBox a refusé ({r.status_code})")  # 502 également
    return r                                              # Réponse, analysée par la fonction appelante


def id_cluster():                                         # Identifiant NetBox du cluster docker-local
    r = appeler("GET", f"{N}/clusters/", params={"name": CLUSTER})  # Recherche du cluster par son nom
    resultats = r.json()["results"]                       # Liste des clusters trouvés, vide si aucun
    if not resultats:                                     # Le cluster n'existe pas dans NetBox
        raise HTTPException(status_code=502, detail=f"Cluster {CLUSTER} absent de NetBox")  # Configuration manquante
    return resultats[0]["id"]                             # Identifiant du premier cluster trouvé


def trouver_vm(nom):                                      # Identifiant de la machine virtuelle d'un conteneur, ou None
    r = appeler("GET", f"{N}/virtual-machines/",          # Recherche dans les machines virtuelles
                params={"name": nom, "cluster_id": id_cluster()})  # Par nom, dans le cluster docker-local
    resultats = r.json()["results"]                       # Liste des machines trouvées, vide si aucune
    return resultats[0]["id"] if resultats else None      # Identifiant de la machine, ou None si elle n'existe pas


def changer_statut(nom, statut):                          # Met la fiche d'un conteneur au statut voulu, en la créant si besoin
    id_vm = trouver_vm(nom)                               # Identifiant de la fiche, ou None
    if id_vm is None:                                     # Pas de fiche (conteneur antérieur au TP6, ou fiche perdue)
        appeler("POST", f"{N}/virtual-machines/",         # Création de la fiche : on réconcilie l'inventaire
                json={"name": nom, "cluster": id_cluster(), "status": statut})  # Même nom que le conteneur
        return                                            # Fiche créée directement au bon statut
    appeler("PATCH", f"{N}/virtual-machines/{id_vm}/",    # PATCH : seul le champ envoyé est modifié
            json={"status": statut})                      # Nouveau statut : active ou offline


def creer_vm(nom):                                        # Déclare un conteneur dans NetBox, au statut active
    changer_statut(nom, "active")                         # Crée la fiche, ou réactive une fiche restée d'un essai précédent


def supprimer_vm(nom):                                    # Supprime la fiche d'un conteneur
    id_vm = trouver_vm(nom)                               # Identifiant de la fiche, ou None
    if id_vm is None:                                     # Aucune fiche : rien à supprimer
        return                                            # Idempotent : supprimer deux fois ne produit pas d'erreur
    appeler("DELETE", f"{N}/virtual-machines/{id_vm}/")   # Suppression de la fiche (NetBox répond 204)
