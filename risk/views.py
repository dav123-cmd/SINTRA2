from django.shortcuts import render

# Create your views here.
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .service import monitor


@api_view(["GET"])
def status(request):
    return Response(monitor())