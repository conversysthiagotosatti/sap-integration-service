"""
Views da API REST: autenticação JWT configurável para rotas /api/* deste módulo.
"""
from django.conf import settings
from rest_framework.permissions import AllowAny
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from security.authentication import BearerJWTAuthentication


class JWTAPIView(APIView):
    """Rotas SAP usam JWT, exceto quando API_AUTH_REQUIRED=false no ambiente."""

    authentication_classes = [BearerJWTAuthentication] if settings.API_AUTH_REQUIRED else []
    permission_classes = [IsAuthenticated] if settings.API_AUTH_REQUIRED else [AllowAny]
