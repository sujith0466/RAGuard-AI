import { useState } from 'react'
import { Link, useInRouterContext } from 'react-router-dom'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'
import { useAuth } from '@/hooks/useAuth'
import { useToast } from '@/hooks/useToast'
import { Button, Input, Label } from '../common'
import { Mail, Lock, Eye, EyeOff, Building, User, Hash } from 'lucide-react'
import { PasswordStrength } from './PasswordStrength'
import { GoogleAuthButton } from './GoogleAuthButton'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'

// Add focus callback props for AI Assistant integration
interface BaseFormProps {
  onSuccess: () => void
  onFocusChange?: (field: 'email' | 'password' | 'password_visible' | 'idle') => void
  onError?: () => void
}

// ---------------------------------------------------------
// PASSWORD VISIBILITY TOGGLE (ANIMATED & ACCESSIBLE)
// ---------------------------------------------------------

interface PasswordVisibilityToggleProps {
  isVisible: boolean
  onToggle: () => void
  ariaLabel: string
}

function PasswordVisibilityToggle({ isVisible, onToggle, ariaLabel }: PasswordVisibilityToggleProps) {
  const shouldReduceMotion = useReducedMotion()

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={ariaLabel}
      title={ariaLabel}
      aria-pressed={isVisible}
      className="p-1 rounded text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-primary transition-colors inline-flex items-center justify-center cursor-pointer"
    >
      <AnimatePresence mode="wait" initial={false}>
        <motion.span
          key={isVisible ? 'visible' : 'hidden'}
          initial={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, scale: 0.8, rotate: isVisible ? -8 : 8 }}
          animate={{ opacity: 1, scale: 1, rotate: 0 }}
          exit={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, scale: 0.8, rotate: isVisible ? 8 : -8 }}
          transition={{ duration: 0.15, ease: 'easeOut' }}
          className="inline-flex items-center justify-center"
        >
          {isVisible ? <Eye className="h-4 w-4" /> : <EyeOff className="h-4 w-4" />}
        </motion.span>
      </AnimatePresence>
    </button>
  )
}

// ---------------------------------------------------------
// LOGIN FORMS
// ---------------------------------------------------------

const loginSchema = z.object({
  email: z.string().email('Please enter a valid email address'),
  password: z.string().min(1, 'Password is required'),
})
type LoginFormData = z.infer<typeof loginSchema>

function ForgotPasswordLink() {
  const inRouter = useInRouterContext()
  const className = "text-xs font-medium text-primary hover:underline outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
  if (inRouter) {
    return (
      <Link to="/auth/forgot-password" className={className}>
        Forgot Password?
      </Link>
    )
  }
  return (
    <a href="/auth/forgot-password" className={className}>
      Forgot Password?
    </a>
  )
}

export function LoginForm({ onSuccess, onFocusChange, onError }: BaseFormProps) {
  const { login } = useAuth()
  const { toast } = useToast()
  const [isLoading, setIsLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)

  const { register, handleSubmit, formState: { errors } } = useForm<LoginFormData>({
    resolver: zodResolver(loginSchema),
  })

  const onSubmit = async (data: LoginFormData) => {
    setIsLoading(true)
    try {
      await login(data)
      onSuccess()
    } catch (error: unknown) {
      if (onError) onError()
      toast({
        title: 'Authentication Failed',
        message: (error as Error).message || 'Invalid email or password',
        type: 'error',
      })
      setIsLoading(false)
    }
  }

  return (
    <motion.form
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -10 }}
      onSubmit={handleSubmit(onSubmit)}
      className="space-y-5"
    >
      <div className="space-y-2.5">
        <Label htmlFor="email">Email</Label>
        <Input
          id="email"
          type="email"
          placeholder="name@example.com"
          autoComplete="email"
          autoFocus
          onFocus={() => onFocusChange?.('email')}

          leftIcon={<Mail className="h-4 w-4" />}
          error={errors.email?.message}
          {...register('email')}
        />
      </div>

      <div className="space-y-2.5">
        <div className="flex items-center justify-between">
          <Label htmlFor="password">Password</Label>
          <ForgotPasswordLink />
        </div>
        <Input
          id="password"
          type={showPassword ? "text" : "password"}
          autoComplete="current-password"
          onFocus={() => onFocusChange?.(showPassword ? 'password_visible' : 'password')}

          leftIcon={<Lock className="h-4 w-4" />}
          rightIcon={
            <PasswordVisibilityToggle
              isVisible={showPassword}
              onToggle={() => {
                const next = !showPassword
                setShowPassword(next)
                onFocusChange?.(next ? 'password_visible' : 'password')
              }}
              ariaLabel={showPassword ? 'Hide password' : 'Show password'}
            />
          }
          error={errors.password?.message}
          {...register('password')}
        />
      </div>

      <div className="flex items-center space-x-2 pt-1 pb-3">
        <input type="checkbox" id="remember" className="rounded border-border/50 bg-surface text-primary focus:ring-primary shadow-sm" />
        <label htmlFor="remember" className="text-sm font-medium text-muted-foreground cursor-pointer select-none">
          Remember Me
        </label>
      </div>

      <Button type="submit" className="w-full h-11 shadow-md shadow-primary/10" isLoading={isLoading}>
        Login
      </Button>

      <GoogleAuthButton />
    </motion.form>
  )
}

// ---------------------------------------------------------
// REGISTRATION FORMS
// ---------------------------------------------------------

const baseRegisterSchema = {
  fullName: z.string().min(2, 'Full name must be at least 2 characters'),
  email: z.string().email('Please enter a valid email address'),
  password: z
    .string()
    .min(8, 'Password must be at least 8 characters')
    .regex(/[A-Z]/, 'Password must contain at least one uppercase letter')
    .regex(/[a-z]/, 'Password must contain at least one lowercase letter')
    .regex(/\d/, 'Password must contain at least one number')
    .regex(/[^A-Za-z0-9]/, 'Password must contain at least one special character'),
  confirmPassword: z.string(),
  acceptTerms: z.literal(true, {
    errorMap: () => ({ message: "You must accept the terms" }),
  }),
}

const identityRegisterSchema = z.object({
  ...baseRegisterSchema,
}).refine((data) => data.password === data.confirmPassword, {
  message: "Passwords don't match",
  path: ["confirmPassword"],
})

export function IdentityRegisterForm({ onSuccess, onFocusChange, onError }: BaseFormProps) {
  const { register: registerAuth } = useAuth()
  const { toast } = useToast()
  const [isLoading, setIsLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirmPassword, setShowConfirmPassword] = useState(false)

  const { register, handleSubmit, watch, formState: { errors } } = useForm<z.infer<typeof identityRegisterSchema>>({
    resolver: zodResolver(identityRegisterSchema),
  })

  const passwordVal = watch('password')

  const onSubmit = async (data: z.infer<typeof identityRegisterSchema>) => {
    setIsLoading(true)
    try {
      await registerAuth({
        email: data.email,
        password: data.password,
        confirmPassword: data.confirmPassword,
        fullName: data.fullName,
      })
      onSuccess()
    } catch (error: unknown) {
      if (onError) onError()
      toast({ title: 'Registration Failed', message: (error as Error).message || 'Something went wrong', type: 'error' })
      setIsLoading(false)
    }
  }

  return (
    <motion.form
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -10 }}
      onSubmit={handleSubmit(onSubmit)}
      className="space-y-5"
    >
      <div className="space-y-2">
        <Label htmlFor="fullName">Full Name</Label>
        <Input
          id="fullName"
          placeholder="Jane Doe"
          onFocus={() => onFocusChange?.('idle')}
          leftIcon={<User className="h-4 w-4 text-muted-foreground" />}
          error={errors.fullName?.message}
          {...register('fullName')}
        />
        {errors.fullName && (
          <p className="text-xs text-destructive mt-1">{errors.fullName.message}</p>
        )}
      </div>

      <div className="space-y-2">
        <Label htmlFor="email">Email</Label>
        <Input
          id="email"
          type="email"
          placeholder="jane@example.com"
          onFocus={() => onFocusChange?.('email')}
          leftIcon={<Mail className="h-4 w-4 text-muted-foreground" />}
          error={errors.email?.message}
          {...register('email')}
        />
        {errors.email && (
          <p className="text-xs text-destructive mt-1">{errors.email.message}</p>
        )}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type={showPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showPassword ? 'password_visible' : 'password')}
            leftIcon={<Lock className="h-4 w-4 text-muted-foreground" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showPassword}
                onToggle={() => {
                  const next = !showPassword
                  setShowPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showPassword ? 'Hide password' : 'Show password'}
              />
            }
            error={errors.password?.message}
            {...register('password')}
          />
          {errors.password && (
            <p className="text-xs text-destructive mt-1">{errors.password.message}</p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="confirmPassword">Confirm Password</Label>
          <Input
            id="confirmPassword"
            type={showConfirmPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showConfirmPassword ? 'password_visible' : 'password')}
            leftIcon={<Lock className="h-4 w-4 text-muted-foreground" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showConfirmPassword}
                onToggle={() => {
                  const next = !showConfirmPassword
                  setShowConfirmPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'}
              />
            }
            error={errors.confirmPassword?.message}
            {...register('confirmPassword')}
          />
          {errors.confirmPassword && (
            <p className="text-xs text-destructive mt-1">{errors.confirmPassword.message}</p>
          )}
        </div>
      </div>

      <PasswordStrength password={passwordVal} />

      <div className="flex items-center space-x-2 pt-1 pb-1">
        <input
          type="checkbox"
          id="acceptTerms"
          {...register('acceptTerms')}
          className="rounded border-border/50 bg-surface text-primary focus:ring-primary shadow-sm"
        />
        <label htmlFor="acceptTerms" className="text-sm font-medium text-muted-foreground cursor-pointer select-none">
          I accept the <span className="text-primary hover:underline">Terms of Service</span>
        </label>
      </div>
      {errors.acceptTerms && (
        <p className="text-xs text-destructive mt-1">{errors.acceptTerms.message}</p>
      )}

      <Button type="submit" className="w-full h-11 shadow-md shadow-primary/10" isLoading={isLoading}>
        Create Account
      </Button>

      <GoogleAuthButton />
    </motion.form>
  )
}

const adminRegisterSchema = z.object({
  ...baseRegisterSchema,
  workspaceName: z.string().min(2, 'Workspace name is required'),
  companyName: z.string().optional(),
}).refine((data) => data.password === data.confirmPassword, {
  message: "Passwords don't match",
  path: ["confirmPassword"],
})

const userRegisterSchema = z.object({
  ...baseRegisterSchema,
  inviteCode: z.string().min(1, 'Invite code is required'),
}).refine((data) => data.password === data.confirmPassword, {
  message: "Passwords don't match",
  path: ["confirmPassword"],
})

export function AdminRegisterForm({ onSuccess, onFocusChange, onError }: BaseFormProps) {
  const { register: registerAuth } = useAuth()
  const { toast } = useToast()
  const [isLoading, setIsLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirmPassword, setShowConfirmPassword] = useState(false)

  const { register, handleSubmit, watch, formState: { errors } } = useForm<z.infer<typeof adminRegisterSchema>>({
    resolver: zodResolver(adminRegisterSchema),
  })

  const passwordVal = watch('password')

  const onSubmit = async (data: z.infer<typeof adminRegisterSchema>) => {
    setIsLoading(true)
    try {
      await registerAuth({
        ...data,
        role: 'admin',
        organizationName: data.companyName,
      })
      onSuccess()
    } catch (error: unknown) {
      if (onError) onError()
      toast({ title: 'Registration Failed', message: (error as Error).message || 'Something went wrong', type: 'error' })
      setIsLoading(false)
    }
  }

  return (
    <motion.form
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -10 }}
      onSubmit={handleSubmit(onSubmit)}
      className="space-y-5"
    >
      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="workspaceName">Workspace Name</Label>
          <Input id="workspaceName" placeholder="Acme Corp AI" onFocus={() => onFocusChange?.('idle')} leftIcon={<Building className="h-4 w-4" />} error={errors.workspaceName?.message} {...register('workspaceName')} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="companyName">Company (Optional)</Label>
          <Input id="companyName" placeholder="Acme Inc" onFocus={() => onFocusChange?.('idle')} leftIcon={<Building className="h-4 w-4" />} {...register('companyName')} />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="fullName">Full Name</Label>
          <Input id="fullName" placeholder="Jane Doe" onFocus={() => onFocusChange?.('idle')} leftIcon={<User className="h-4 w-4" />} error={errors.fullName?.message} {...register('fullName')} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="email">Business Email</Label>
          <Input id="email" type="email" placeholder="jane@acme.com" onFocus={() => onFocusChange?.('email')} leftIcon={<Mail className="h-4 w-4" />} error={errors.email?.message} {...register('email')} />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type={showPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showPassword ? 'password_visible' : 'password')}

            leftIcon={<Lock className="h-4 w-4" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showPassword}
                onToggle={() => {
                  const next = !showPassword
                  setShowPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showPassword ? 'Hide password' : 'Show password'}
              />
            }
            error={errors.password?.message}
            {...register('password')}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="confirmPassword">Confirm Password</Label>
          <Input
            id="confirmPassword"
            type={showConfirmPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showConfirmPassword ? 'password_visible' : 'password')}

            leftIcon={<Lock className="h-4 w-4" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showConfirmPassword}
                onToggle={() => {
                  const next = !showConfirmPassword
                  setShowConfirmPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'}
              />
            }
            error={errors.confirmPassword?.message}
            {...register('confirmPassword')}
          />
        </div>
      </div>

      <PasswordStrength password={passwordVal} />

      <div className="flex items-center space-x-2 pt-2 pb-3">
        <input type="checkbox" id="acceptTermsAdmin" {...register('acceptTerms')} className="rounded border-border/50 bg-surface text-primary focus:ring-primary shadow-sm" />
        <label htmlFor="acceptTermsAdmin" className="text-sm font-medium text-muted-foreground cursor-pointer select-none">
          I accept the <span className="text-primary hover:underline">Terms of Service</span>
        </label>
      </div>

      <Button type="submit" className="w-full h-11 shadow-md shadow-primary/10" isLoading={isLoading}>
        Create Enterprise Workspace
      </Button>

      <GoogleAuthButton />
    </motion.form>
  )
}

export function UserRegisterForm({ onSuccess, onFocusChange, onError }: BaseFormProps) {
  const { register: registerAuth } = useAuth()
  const { toast } = useToast()
  const [isLoading, setIsLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirmPassword, setShowConfirmPassword] = useState(false)

  const { register, handleSubmit, watch, formState: { errors } } = useForm<z.infer<typeof userRegisterSchema>>({
    resolver: zodResolver(userRegisterSchema),
  })

  const passwordVal = watch('password')

  const onSubmit = async (data: z.infer<typeof userRegisterSchema>) => {
    setIsLoading(true)
    try {
      await registerAuth({
        ...data,
        role: 'member',
      })
      onSuccess()
    } catch (error: unknown) {
      if (onError) onError()
      toast({ title: 'Registration Failed', message: (error as Error).message || 'Something went wrong', type: 'error' })
      setIsLoading(false)
    }
  }

  return (
    <motion.form
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -10 }}
      onSubmit={handleSubmit(onSubmit)}
      className="space-y-5"
    >
      <div className="space-y-2.5">
        <Label htmlFor="inviteCode">Workspace Invitation Code</Label>
        <Input id="inviteCode" placeholder="Enter join code" onFocus={() => onFocusChange?.('idle')} leftIcon={<Hash className="h-4 w-4" />} error={errors.inviteCode?.message} {...register('inviteCode')} />
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="fullName">Full Name</Label>
          <Input id="fullName" placeholder="John Doe" onFocus={() => onFocusChange?.('idle')} leftIcon={<User className="h-4 w-4" />} error={errors.fullName?.message} {...register('fullName')} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="email">Email</Label>
          <Input id="email" type="email" placeholder="john@example.com" onFocus={() => onFocusChange?.('email')} leftIcon={<Mail className="h-4 w-4" />} error={errors.email?.message} {...register('email')} />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-2">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type={showPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showPassword ? 'password_visible' : 'password')}

            leftIcon={<Lock className="h-4 w-4" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showPassword}
                onToggle={() => {
                  const next = !showPassword
                  setShowPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showPassword ? 'Hide password' : 'Show password'}
              />
            }
            error={errors.password?.message}
            {...register('password')}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="confirmPassword">Confirm Password</Label>
          <Input
            id="confirmPassword"
            type={showConfirmPassword ? "text" : "password"}
            onFocus={() => onFocusChange?.(showConfirmPassword ? 'password_visible' : 'password')}

            leftIcon={<Lock className="h-4 w-4" />}
            rightIcon={
              <PasswordVisibilityToggle
                isVisible={showConfirmPassword}
                onToggle={() => {
                  const next = !showConfirmPassword
                  setShowConfirmPassword(next)
                  onFocusChange?.(next ? 'password_visible' : 'password')
                }}
                ariaLabel={showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'}
              />
            }
            error={errors.confirmPassword?.message}
            {...register('confirmPassword')}
          />
        </div>
      </div>

      <PasswordStrength password={passwordVal} />

      <div className="flex items-center space-x-2 pt-2 pb-3">
        <input type="checkbox" id="acceptTermsUser" {...register('acceptTerms')} className="rounded border-border/50 bg-surface text-primary focus:ring-primary shadow-sm" />
        <label htmlFor="acceptTermsUser" className="text-sm font-medium text-muted-foreground cursor-pointer select-none">
          I accept the <span className="text-primary hover:underline">Terms of Service</span>
        </label>
      </div>

      <Button type="submit" className="w-full h-11 shadow-md shadow-primary/10" isLoading={isLoading}>
        Join Existing Workspace
      </Button>

      <GoogleAuthButton />
    </motion.form>
  )
}
