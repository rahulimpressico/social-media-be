from fastapi import APIRouter

from app.api.v1 import access, admin, collab, exports, hub, modules, ai, auth, calendar, brands, competitors, media, notes, sheets, workspaces

router = APIRouter(prefix="/api/v1")
router.include_router(exports.router)  # first: "/export" must win over "/{id}" routes
router.include_router(auth.router)
router.include_router(admin.router)
router.include_router(workspaces.router)
router.include_router(access.router)
router.include_router(brands.router)
router.include_router(competitors.router)
router.include_router(media.router)
router.include_router(notes.router)
router.include_router(calendar.router)
router.include_router(sheets.router)
router.include_router(ai.router)
router.include_router(modules.router)
router.include_router(hub.router)
router.include_router(collab.router)
