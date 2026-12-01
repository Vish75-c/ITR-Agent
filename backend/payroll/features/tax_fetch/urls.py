from rest_framework.routers import DefaultRouter

from .api import views

router = DefaultRouter()
router.register("customers", views.CustomerViewSet, basename="customer")
router.register("runs", views.RunViewSet, basename="run")
router.register("needs-you", views.NeedsYouViewSet, basename="needs-you")
router.register("filed-returns", views.FiledReturnViewSet, basename="filed-return")
router.register("files", views.FileViewSet, basename="file")
router.register("audit", views.AuditViewSet, basename="audit")

urlpatterns = router.urls
