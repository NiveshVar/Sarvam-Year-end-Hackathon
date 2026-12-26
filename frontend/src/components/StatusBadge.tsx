import React from 'react';

type Tone = 'green' | 'amber' | 'red' | 'neutral';

const TONE_CLASSES: Record<Tone, string> = {
  green: 'border-ok text-ok bg-surface',
  amber: 'border-warn text-warn bg-surface',
  red: 'border-danger text-danger bg-surface',
  neutral: 'border-border text-ink bg-bg',
};

export const StatusBadge: React.FC<{ label: string; tone?: Tone }> = ({ label, tone = 'neutral' }) => {
  return (
    <span className={`inline-flex items-center px-2.5 py-1 text-xs font-semibold border rounded ${TONE_CLASSES[tone]}`}>
      {label}
    </span>
  );
};

export function absenceStatusTone(status: string): Tone {
  switch (status) {
    case 'confirmed':
      return 'green';
    case 'requested':
    case 'reported':
    case 'leave_approved':
    case 'calling':
    case 'asking':
    case 'accepted':
    case 'awaiting_plan_approval':
    case 'awaiting_approval':
    case 'needs_decision':
    case 'planning':
    case 'needs_clarification':
      return 'amber';
    case 'rejected':
    case 'uncovered':
    case 'unfilled':
    case 'granted_without_cover':
      return 'red';
    default:
      return 'neutral';
  }
}

export function coverStatusTone(status: string): Tone {
  switch (status) {
    case 'accepted':
      return 'green';
    case 'proposed':
    case 'calling':
    case 'pending':
      return 'amber';
    case 'declined':
    case 'expired':
      return 'red';
    default:
      return 'neutral';
  }
}
