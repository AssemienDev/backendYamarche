# Yâmarché Backend (FastAPI)

API FastAPI pour Yâmarché. Elle reçoit le backend critique qui vivait dans le front (`api/` et les écritures Firestore sensibles).

## Démarrage

```powershell
uv sync
uv run uvicorn app.main:app --reload --port 8002
```

- Santé : `GET http://localhost:8002/health`
- Documentation : `http://localhost:8002/docs` (dev uniquement)

## Endpoints de durcissement (phase 2)

- `POST /api/returns` — demande de retour (client), avec contrôle d'éligibilité et notification équipe.
- `PATCH /api/returns/{id}` — actions `review`, `respond`, `cancel`, `pickup`, `received`, `refund`.
- `PATCH /api/users/{uid}` — actions `whitelist`, `status`, `identity`, `role`, `modules`, `courier`, `certified`.
- `POST /api/users/referral-reward` — récompense du parrain après première livraison (appelé par le livreur).
- `/api/catalog/*` — catalogue (`products`, `productCosts`, `categories`, `suppliers`,
  `couriers`, `banners`), codes promo et réglages (`payment`, `referral`).

Ces endpoints remplacent toutes les écritures directes du client sur `orders`, `returns`,
les comptes `users` des autres membres, `publicProfiles.verified`, le catalogue et les
réglages. Les règles Firestore correspondantes refusent désormais ces écritures côté client.
Les lectures sont cloisonnées par module (`blog` ne lit ni commandes, ni clients, ni fournisseurs).

## Base de données : PostgreSQL / Neon (`feat/neon-postgres`)

Migration de Firestore vers PostgreSQL (Neon). Firebase Auth est conservé (les UID ne
changent pas) ; seul le stockage passe en SQL relationnel.

- `DATABASE_URL` : chaîne **poolée** PgBouncer (`*-pooler.*.neon.tech`) pour l'application.
- `DIRECT_URL` : connexion directe, réservée aux migrations Alembic.
- Modèles SQLAlchemy 2 async (`app/models/`, 37 tables) + repositories par domaine
  (`app/repositories/`) qui sérialisent au format historique des documents.
- Extension `vector` (pgvector) pour l'index sémantique du menu/RAG (`vector(512)`).
- Les anciens endpoints Firestore cohabitent le temps du portage domaine par domaine.

Développement local (Postgres Docker, même schéma que Neon) :

```powershell
docker compose up -d db
uv run alembic upgrade head
uv run alembic downgrade base   # rollback complet vérifié
```

Tests d'intégration Postgres (base `yamarche_test`, sautés si Docker est arrêté) :

```powershell
uv run pytest tests/test_postgres_repositories.py -q
```

Migration des données Firestore → Neon (`scripts/firestore_to_postgres.py`, dry-run par défaut) :

```powershell
uv run python scripts/firestore_to_postgres.py                  # audit des 3 projets
uv run python scripts/firestore_to_postgres.py --apply          # import idempotent
uv run python scripts/firestore_to_postgres.py --apply --project core
```

Le projet `core` est importé et vérifié (28 users, 25 orders, 4 products…). `live` et
`community` exigent des comptes de service Firestore autorisés (403 IAM sinon).

Les recettes officielles (621 recettes du catalogue + 7 recettes d'exemple) n'étaient
pas dans `core` : elles vivaient dans l'ancien Firestore `community` (inaccessible) et
dans les fichiers `app/data/recettes-catalogue.json` / `recipes-sample.json`. Les
importer/réimporter dans `recipes` (idempotent, dry-run par défaut) :

```powershell
uv run python scripts/seed_official_recipes.py
uv run python scripts/seed_official_recipes.py --apply
```

Phase 2 : `/api/users/*`, `/api/catalog/*`, `/api/order*`, `/api/orders/*`, `/api/returns`,
`/api/delivery`, `/api/jeko`, `/api/notifications` et `/api/push` lisent/écrivent via les
repositories Postgres (`Depends(get_session)`). `security.get_user_doc`, les claims
Firebase et la certification lisent aussi Postgres en priorité (repli Firestore si
`DATABASE_URL` est absent).

Phases 3-4 : tout le reste est porté — `/api/me`, lectures (`/api/waitlist` en GET),
communauté/blog, menu/RAG (pgvector), liste d'attente (`POST /api/waitlist` :
join/check/claim/approve/notify/revoke), formulaire fournisseur, aperçu de partage
(`/api/share`), rappel panier (cron) et signature Cloudinary. La liste d'attente et
le partage ne lisent plus Firestore du tout. Côté frontend, `/r/:id` est proxifié
(rewrite Vercel) vers `https://backend-yamarche.vercel.app/api/share?id=:id`.

## Tests et qualité

```powershell
uv run ruff check app tests
uv run mypy app
uv run pytest
```

## Déploiement Vercel

- Entrée : `app/main.py`
- `vercel.json` configure une seule fonction FastAPI.
- Variables d'environnement : copier `.env.example` et renseigner les secrets côté Vercel.
- Production : `ENVIRONMENT=production` + `DATABASE_URL` (poolée) / `DIRECT_URL` (directe) Neon obligatoires.
- Migrations : `uv run alembic upgrade head` avec `DIRECT_URL` pointant sur Neon.