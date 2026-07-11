export type MeResponse = {
  id: string;
  email: string;
  name: string;
  role: 'uponai_admin' | 'tenant_user';
  tenant_id: string | null;
  last_login_at: string | null;
};

export type InvitationStatus = 'pending' | 'accepted' | 'expired' | 'revoked';

export type InvitationResponse = {
  id: string;
  email: string;
  tenant_name: string;
  status: InvitationStatus;
  expires_at: string;
  accepted_at: string | null;
  created_at: string;
  inviter_user_id: string;
  /** Raw token, only returned on creation. Always null on list responses. */
  token: string | null;
  /** Full signup URL, only returned on creation. */
  signup_url: string | null;
};

export type SignupInvitationDetails = {
  email: string;
  tenant_name: string;
  expires_at: string;
};

export type SignupResponse = {
  tenant_id: string;
  user_id: string;
  message: string;
};
