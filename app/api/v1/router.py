from fastapi import APIRouter

from app.api.v1.endpoints import auth, cart_reminder, cloudinary, delivery, health, orders, payments, share

api_router = APIRouter()

# Endpoints à ajouter au fur et à mesure des phases de migration :
# notifications (push),
# waitlist, suppliers, menu.
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(orders.router)
api_router.include_router(payments.router)
api_router.include_router(delivery.router)
api_router.include_router(cloudinary.router)
api_router.include_router(share.router)
api_router.include_router(cart_reminder.router)