from fastapi import APIRouter

from app.api.v1.endpoints import (
    cart_reminder,
    catalog,
    cloudinary,
    community,
    delivery,
    health,
    me,
    menu,
    notifications,
    order_status,
    orders,
    payments,
    push,
    reads,
    returns,
    share,
    users,
    waitlist,
)

api_router = APIRouter()

# Endpoints à ajouter au fur et à mesure des phases de migration :
# waitlist, suppliers, menu.
api_router.include_router(health.router)
api_router.include_router(me.router)
api_router.include_router(reads.router)
api_router.include_router(community.router)
api_router.include_router(menu.router)
api_router.include_router(catalog.router)
api_router.include_router(orders.router)
api_router.include_router(order_status.router)
api_router.include_router(payments.router)
api_router.include_router(delivery.router)
api_router.include_router(cloudinary.router)
api_router.include_router(share.router)
api_router.include_router(cart_reminder.router)
api_router.include_router(push.router)
api_router.include_router(notifications.router)
api_router.include_router(returns.router)
api_router.include_router(users.router)
api_router.include_router(waitlist.router)