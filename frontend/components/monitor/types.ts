export interface LinkedStudent {
  student_id: string;
  email?: string | null;
  username?: string | null;
  nickname: string | null;
  grade?: number | null;
  is_active?: boolean;
  assigned_api_key_id?: string | null;
  assigned_api_key_label?: string | null;
  assigned_api_key_status?: string | null;
  owner_parent_id?: string | null;
  created_at: string;
}

export interface ParentApiKeyAssignedStudent {
  student_id: string;
  username?: string | null;
  nickname?: string | null;
}

export interface ParentApiKeyItem {
  id: string;
  label: string;
  key_masked: string;
  key_fingerprint: string;
  is_default: boolean;
  status: "ACTIVE" | "INVALID" | "QUOTA_EXCEEDED" | string;
  last_verified_at?: string | null;
  last_error_message?: string | null;
  is_shared_key?: boolean;
  assigned_students?: ParentApiKeyAssignedStudent[];
  created_at: string;
  updated_at?: string | null;
}

export interface ApiKeyGuideData {
  source: "CLOUDINARY" | "YOUTUBE" | "NONE" | string;
  video_url?: string | null;
  video_public_id?: string | null;
  thumbnail_url?: string | null;
  ai_studio_url: string;
  steps: string[];
  updated_at?: string | null;
}

export const MONITOR_EVENTS = {
  REFRESH_STUDENTS: "SK_MONITOR_REFRESH_STUDENTS",
  OPEN_ADD_STUDENT: "SK_MONITOR_OPEN_ADD_STUDENT",
  KEYS_UPDATED: "SK_PARENT_KEYS_UPDATED",
  OPEN_ADD_API_KEY: "SK_OPEN_ADD_API_KEY",
} as const;
