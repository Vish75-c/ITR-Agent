"""Session sign-in for the React app (same origin through the Vite proxy)."""

from django.contrib.auth import authenticate, login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


def _user(request):
    u = request.user
    return {"username": u.username, "is_staff": u.is_staff} if u.is_authenticated else None


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SessionView(APIView):
    """GET: who is signed in (and set the CSRF cookie the app sends back as X-CSRFToken)."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"user": _user(request)})


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        user = authenticate(request, username=request.data.get("username", ""),
                            password=request.data.get("password", ""))
        if user is None or not user.is_active:
            return Response({"error": "Wrong username or password."}, status=400)
        login(request, user)
        return Response({"user": _user(request)})


class LogoutView(APIView):
    def post(self, request):
        logout(request)
        return Response({"user": None})
