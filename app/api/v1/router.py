from fastapi import APIRouter

from app.api.v1.endpoints import health

api_router = APIRouter()

# Endpoints à ajouter au fur et à mesure des phases de migration :
# orders, payments (jeko), delivery, auth (firebase-token), notifications (push),
# cloudinary, waitlist, suppliers, share, cart_reminder, menu.
api_router.include_router(health.router)