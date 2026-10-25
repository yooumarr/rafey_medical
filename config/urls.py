"""Root URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

admin.site.site_header = "Rafey Medical — Administration"
admin.site.site_title = "Rafey Medical"
admin.site.index_title = "Shop data"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("core.urls")),
    path("billing/", include("billing.urls")),
    path("items/", include("catalog.urls")),
    path("stock/", include("inventory.urls")),
    path("ledger/", include("ledger.urls")),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
