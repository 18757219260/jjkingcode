export interface Session {
  id: string;
  title: string;
  created_at: number;
  last_active: number;
  message_count: number;
  folder_id: number | null;
}

export interface Folder {
  id: number;
  name: string;
  created_at: number;
  session_count: number;
}

export interface UserInfo {
  id: number;
  username: string;
  is_admin: boolean;
  created_at?: number;
}
