import client from './client';

interface OnboardingStatus {
  completed: boolean;
  dismissed: boolean;
}

export const onboardingAPI = {
  getStatus: () => client.get<OnboardingStatus>('/api/onboarding/status'),
  dismiss: () => client.post<{ dismissed: boolean }>('/api/onboarding/dismiss'),
};
