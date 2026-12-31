from rest_framework import serializers
from .models import Company, CompanyMember
from accounts.serializers import UserListSerializer


class CompanyMemberSerializer(serializers.ModelSerializer):
    """Serializer for company members"""
    user = UserListSerializer(read_only=True)
    role_display = serializers.CharField(source='get_role_display', read_only=True)

    class Meta:
        model = CompanyMember
        fields = ('id', 'user', 'role', 'role_display', 'is_active', 'joined_at')


class CompanySerializer(serializers.ModelSerializer):
    """Serializer for company"""
    created_by = UserListSerializer(read_only=True)
    members_count = serializers.SerializerMethodField()
    mbank_qr_url = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = (
            'id', 'name', 'legal_name', 'inn', 'address', 'phone', 'email',
            'website', 'logo', 'description', 'is_active', 'created_at',
            'updated_at', 'created_by', 'members_count',
            'mbank_phone', 'mbank_qr_image', 'mbank_qr_url',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')

    def get_members_count(self, obj):
        return obj.members.filter(is_active=True).count()

    def get_mbank_qr_url(self, obj):
        # Загруженное фото имеет приоритет: касса показывает именно его,
        # генерация по номеру остаётся запасным вариантом.
        if not obj.mbank_qr_image and not obj.mbank_phone:
            return None
        request = self.context.get('request')
        url = f'/api/v1/companies/{obj.id}/mbank-qr/'
        if request:
            return request.build_absolute_uri(url)
        return url


class CompanyDetailSerializer(CompanySerializer):
    """Detailed serializer for company with members"""
    members = CompanyMemberSerializer(many=True, read_only=True)

    class Meta(CompanySerializer.Meta):
        fields = CompanySerializer.Meta.fields + ('members',)


class CompanyListSerializer(serializers.ModelSerializer):
    """Serializer for company list"""
    members_count = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ('id', 'name', 'inn', 'phone', 'email', 'is_active', 'members_count', 'mbank_phone', 'mbank_qr_image')

    def get_members_count(self, obj):
        return obj.members.filter(is_active=True).count()


class AddMemberSerializer(serializers.Serializer):
    """Serializer for adding member to company"""
    user_id = serializers.IntegerField()
    role = serializers.ChoiceField(choices=CompanyMember.ROLE_CHOICES)
