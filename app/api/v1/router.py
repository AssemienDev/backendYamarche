from fastapi import APIRouter

from app.api.v1.endpoints import auth, delivery, health, orders, payments

api_router = APIRouter()

# Endpoints à ajouter au fur et à mesure des phases de migration :
# notifications (push),
# cloudinary, waitlist, suppliers, share, cart_reminder, menu.
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(orders.router)
api_router.include_router(payments.router)
api_router.include_router(delivery.router)