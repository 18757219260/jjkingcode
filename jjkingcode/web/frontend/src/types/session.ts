export interface Session {
  id: string;
  project_id?: string;
  project_path?: string;
  title: string;
  created_at: number;
  last_active: number;
  message_count: number;
  folder_id: number | null;
  busy?: boolean;
}

export interface Folder {
  id: number;
  project_id?: string;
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
