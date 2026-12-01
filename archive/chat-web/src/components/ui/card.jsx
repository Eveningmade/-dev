import React from 'react';
import { cn } from '../../lib/utils';

export function Card({ className, ...props }) {
  return <div className={cn('rounded-lg border border-gray-200 bg-white', className)} {...props} />;
}

export function CardHeader({ className, ...props }) {
  return <div className={cn('border-b border-gray-200 px-4 py-3', className)} {...props} />;
}

export function CardBody({ className, ...props }) {
  return <div className={cn('p-4', className)} {...props} />;
}
