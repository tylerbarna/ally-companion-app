export enum AuthenticationType {
  FINGERPRINT = 1,
  FACIAL_RECOGNITION = 2,
  IRIS = 3,
}

let mockHasHardware = true;
let mockIsEnrolled = true;
let mockNextSuccess = true;

export function __configureLocalAuthMock(opts: {
  hasHardware?: boolean;
  isEnrolled?: boolean;
  nextSuccess?: boolean;
}): void {
  if (opts.hasHardware !== undefined) mockHasHardware = opts.hasHardware;
  if (opts.isEnrolled !== undefined) mockIsEnrolled = opts.isEnrolled;
  if (opts.nextSuccess !== undefined) mockNextSuccess = opts.nextSuccess;
}

export async function hasHardwareAsync(): Promise<boolean> {
  return mockHasHardware;
}

export async function isEnrolledAsync(): Promise<boolean> {
  return mockIsEnrolled;
}

export async function supportedAuthenticationTypesAsync(): Promise<AuthenticationType[]> {
  return mockHasHardware ? [AuthenticationType.FACIAL_RECOGNITION] : [];
}

export async function authenticateAsync(): Promise<{
  success: boolean;
  error?: string;
}> {
  return mockNextSuccess
    ? { success: true }
    : { success: false, error: 'user_cancel' };
}
