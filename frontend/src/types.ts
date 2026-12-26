export interface LanguageEntry {
  code: string;
  native_name: string;
  bcp47: string;
  font_family: string;
  tts_speaker: string | null;
}

export interface LanguageRegistry {
  default: string;
  languages: LanguageEntry[];
}

export interface WorkerPortalLinkDTO {
  id: number;
  token: string;
  url: string;
  expires_at: string;
  whatsapp_url: string;
}

export interface WorkerDTO {
  id: number;
  name: string;
  phone: string;
  language: string;
  skill_ids: string[];
  has_smartphone: boolean;
  active: boolean;
  portal_link: WorkerPortalLinkDTO | null;
}

export interface MachineDTO {
  id: string;
  name: string;
  staff_required: number;
  sort_order?: number;
}

export interface ShiftDTO {
  id: string;
  name: string;
  start_time: string;
  end_time: string;
  sort_order?: number;
}

export interface SettingsDTO {
  min_rest_hours: number;
  max_weekly_hours: number;
  reply_timeout_minutes: number;
  portal_link_expiry_days: number;
  supervisor_language: string;
}

export interface BoardWorkerDTO {
  assignment_id: number;
  worker_id: number;
  name: string;
  language: string;
  has_smartphone: boolean;
  is_absent: boolean;
  absence_id: number | null;
  absence_status: string | null;
}

export interface BoardCellDTO {
  machine_id: string;
  staff_required: number;
  present_count: number;
  gap: number;
  workers: BoardWorkerDTO[];
}

export interface BoardShiftRowDTO {
  shift_id: string;
  start_time: string;
  end_time: string;
  cells: BoardCellDTO[];
}

export interface AbsenceSummaryDTO {
  id: number;
  worker_id: number;
  worker_name: string;
  worker_language: string;
  date: string;
  shift_id: string;
  machine_id: string | null;
  reason: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  has_audio: boolean;
  transcript: string | null;
  transcript_lang: string | null;
  pending_request_count: number;
  pending_notice_count: number;
}

export interface MoveDTO {
  worker_id: number;
  date: string;
  shift_id: string;
  from_machine_id: string | null;
  to_machine_id: string;
}

export interface WhatsAppLinkDTO {
  url: string;
  text: string;
  link: string;
}

export interface CoverRequestDTO {
  id: number;
  absence_id: number;
  plan_key: string;
  worker_asked_id: number;
  worker_name: string;
  worker_language: string;
  worker_has_smartphone: boolean;
  move: MoveDTO | null;
  proposed_moves: MoveDTO[];
  status: string;
  cancelled_reason: string | null;
  cancellation_notified_at: string | null;
  needs_cancellation_notice: boolean;
  confirmed_on_supervisor_device: boolean;
  confirmed_via_call?: boolean;
  confirmed_via_voice_screen?: boolean;
  reply_transcript?: string | null;
  reply_audio_url?: string | null;
  plan_approved_at?: string | null;
  latest_call?: {
    id: number;
    attempt_id: string;
    status: string;
    answer: 'yes' | 'no' | 'unclear' | null;
    language_name: string;
    created_at: string;
    completed_at: string | null;
  } | null;
  expires_at: string;
  revoked_at: string | null;
  responded_at: string | null;
  whatsapp_cover: WhatsAppLinkDTO | null;
  whatsapp_cancellation: WhatsAppLinkDTO | null;
  cover_link: string | null;
}

export interface RejectionReasonDTO {
  code: string;
  params: Record<string, unknown>;
  message: string;
}

export interface WorkerRejectionDTO {
  worker_id: number;
  worker_name: string;
  reasons: RejectionReasonDTO[];
}

export interface AbsenceDetailDTO extends AbsenceSummaryDTO {
  translated_transcript: string | null;
  audio_url: string | null;
  active_plan_key: string | null;
  active_plan_requests: CoverRequestDTO[];
  all_requests: CoverRequestDTO[];
  rejections: WorkerRejectionDTO[];
}

export interface BoardResponseDTO {
  date: string;
  today: string;
  demo_date: string;
  machines: MachineDTO[];
  shifts: ShiftDTO[];
  grid: BoardShiftRowDTO[];
  open_absences: AbsenceSummaryDTO[];
  pending_cancellation_notices: CoverRequestDTO[];
}

export interface AuditLogDTO {
  id: number;
  created_at: string;
  actor: string;
  action: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
}

export interface RosterResponseDTO {
  date: string;
  shifts: ShiftDTO[];
  machines: MachineDTO[];
  workers: Array<{
    id: number;
    name: string;
    language: string;
    active: boolean;
    skill_ids: string[];
    rolling_7d_hours: number;
    max_weekly_hours: number;
  }>;
  assignments: Array<{
    id: number;
    date: string;
    shift_id: string;
    machine_id: string;
    worker_id: number;
    worker_name: string;
  }>;
}
