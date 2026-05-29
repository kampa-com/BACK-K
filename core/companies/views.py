from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.shortcuts import get_object_or_404
from utils.api import apply_ordering, apply_search, paginate_response

from .models import Company, CompanyMember
from .serializers import (
    CompanySerializer,
    CompanyDetailSerializer,
    CompanyListSerializer,
    CompanyMemberSerializer,
    AddMemberSerializer
)
from accounts.permissions import IsSuperAdmin, IsCompanyAdmin
from accounts.models import User


class CompanyViewSet(viewsets.ModelViewSet):
    """ViewSet for Company model"""
    queryset = Company.objects.all()
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'list':
            return CompanyListSerializer
        elif self.action == 'retrieve':
            return CompanyDetailSerializer
        return CompanySerializer

    def get_queryset(self):
        user = self.request.user

        # Super admin can see all companies
        if user.is_super_admin:
            return Company.objects.all()

        # Others can only see companies they belong to
        return user.companies.all()

    def perform_create(self, serializer):
        # Save company with current user as creator
        company = serializer.save(created_by=self.request.user)

        # Add creator as owner of the company
        CompanyMember.objects.create(
            company=company,
            user=self.request.user,
            role='owner'
        )

    @action(detail=True, methods=['get'])
    def members(self, request, pk=None):
        """Get company members"""
        company = self.get_object()
        members = company.members.filter(is_active=True)
        role = request.query_params.get('role')
        if role:
            members = members.filter(role=role)
        members = apply_search(members, request, ['user__first_name', 'user__last_name', 'user__email'])
        members = apply_ordering(members, request, ['created_at', 'role', 'user__first_name', 'user__email'], ['-created_at'])
        return paginate_response(request, members, CompanyMemberSerializer)

    @action(detail=True, methods=['post'], permission_classes=[IsCompanyAdmin])
    def add_member(self, request, pk=None):
        """Add member to company"""
        company = self.get_object()
        serializer = AddMemberSerializer(data=request.data)

        if serializer.is_valid():
            user = get_object_or_404(User, id=serializer.validated_data['user_id'])

            # Check if user is already a member
            if CompanyMember.objects.filter(company=company, user=user).exists():
                return Response(
                    {'detail': 'Пользователь уже является участником компании'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Add user as member
            member = CompanyMember.objects.create(
                company=company,
                user=user,
                role=serializer.validated_data['role']
            )

            return Response(
                CompanyMemberSerializer(member).data,
                status=status.HTTP_201_CREATED
            )

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'], permission_classes=[IsCompanyAdmin])
    def remove_member(self, request, pk=None):
        """Remove member from company"""
        company = self.get_object()
        user_id = request.data.get('user_id')

        if not user_id:
            return Response(
                {'detail': 'user_id обязателен'},
                status=status.HTTP_400_BAD_REQUEST
            )

        member = get_object_or_404(CompanyMember, company=company, user_id=user_id)

        # Don't allow removing owner
        if member.role == 'owner':
            return Response(
                {'detail': 'Нельзя удалить владельца компании'},
                status=status.HTTP_400_BAD_REQUEST
            )

        member.delete()
        return Response({'detail': 'Участник удален'}, status=status.HTTP_204_NO_CONTENT)
