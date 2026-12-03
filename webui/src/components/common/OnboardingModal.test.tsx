import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import en from '@/locales/en-US/common.json';
import zh from '@/locales/zh-CN/common.json';
import OnboardingModal from './OnboardingModal';

const { dismiss, settings } = vi.hoisted(() => ({ dismiss: vi.fn(), settings: { language: 'zh' } }));
vi.mock('@/api/onboarding', () => ({ onboardingAPI: { dismiss } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({
  t: (key: string) => key.split('.').reduce<unknown>((value, part) =>
    (value as Record<string, unknown>)?.[part], settings.language === 'zh' ? zh : en) ?? key,
}) }));

function Location() { return <output>{useLocation().pathname}</output>; }
function openGuide() {
  const onClose = vi.fn();
  render(<MemoryRouter><OnboardingModal onClose={onClose} /><Location /></MemoryRouter>);
  return onClose;
}

describe('first-run guide', () => {
  beforeEach(() => {
    dismiss.mockReset().mockResolvedValue({ data: { dismissed: true } });
    settings.language = 'zh';
  });

  it.each([
    ['zh', '开始使用 AegisOps', '前往模型清单'],
    ['en', 'Get started with AegisOps', 'Open Models'],
  ])('shows a vendor-neutral, credential-free guide in %s', (language, title, action) => {
    settings.language = language;
    openGuide();
    const dialog = screen.getByRole('dialog', { name: title });
    expect(dialog.textContent).not.toMatch(/ThreatBook|微步|API Key|MCP/i);
    expect(dialog.querySelector('input, select, a')).toBeNull();
    expect(screen.getByRole('button', { name: action })).toBeVisible();
    expect(dismiss).not.toHaveBeenCalled();
  });

  it('dismisses before directing the user to the dedicated Models page', async () => {
    const onClose = openGuide();
    await userEvent.click(screen.getByRole('button', { name: '前往模型清单' }));
    await screen.findByText('/models');
    expect(dismiss).toHaveBeenCalledExactlyOnceWith();
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('allows skipping and retries a failed preference save', async () => {
    dismiss.mockRejectedValueOnce(new Error('offline'));
    const onClose = openGuide();
    const skip = screen.getByRole('button', { name: '先浏览工作台' });
    await userEvent.click(skip);
    expect(await screen.findByRole('alert')).toHaveTextContent('未能保存引导状态');
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.click(skip);
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(screen.getByText('/')).toBeInTheDocument();
  });

  it('treats Escape as a dismiss action', async () => {
    const onClose = openGuide();
    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }));
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(dismiss).toHaveBeenCalledExactlyOnceWith();
  });
});
