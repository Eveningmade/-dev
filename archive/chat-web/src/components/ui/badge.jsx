import React from 'react';
import { cn } from '../../lib/utils';

const TONES = {
  neutral: 'bg-gray-100 text-gray-600',
  brand: 'bg-brand-soft text-brand',
  danger: 'bg-red-50 text-red-700',
  warning: 'bg-amber-50 text-amber-700',
};

export function Badge({ tone = 'neutral', className, ...props }) {
  return (
    <span
      className={cn('inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium', TONES[tone] || TONES.neutral, className)}
      {...props}
    />
  );
}
