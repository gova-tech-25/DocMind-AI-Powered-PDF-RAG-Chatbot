import { z } from 'zod';

export const loginSchema = z.object({
  email: z.email({ error: 'Invalid email address' }),
  password: z.string().min(1, 'Enter your password'),
  remember_me: z.boolean().optional(),
});

export const registerSchema = z.object({
  email: z.email({ error: 'Invalid email address' }),
  password: z.string()
    .refine((value) => Array.from(value).length >= 8, 'Password must be at least 8 characters')
    .refine((value) => new TextEncoder().encode(value).length <= 72, 'Password must be at most 72 bytes in UTF-8'),
  full_name: z.string().trim().optional(),
});

export type LoginFormData = z.infer<typeof loginSchema>;
export type RegisterFormData = z.infer<typeof registerSchema>;
