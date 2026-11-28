from django.urls import path

from .views import DeliveredView, LocationCheckView, ResolveView, SharedCardView

urlpatterns = [
    path("landmarks/resolve/", ResolveView.as_view(), name="api_resolve"),
    path("cards/<str:token>/", SharedCardView.as_view(), name="api_card"),
    path("cards/<str:token>/delivered/", DeliveredView.as_view(), name="api_delivered"),
    path("addresses/<str:address_id>/location-check/", LocationCheckView.as_view(), name="api_location_check"),
]