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
- Production : `ENVIRONMENT=production`, `SEED_DEMO` non applicable (pas de base SQL).