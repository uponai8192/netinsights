import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { FieldHelp } from './FieldHelp';

describe('FieldHelp', () => {
  it('renders a trigger button with default aria-label "More information"', () => {
    render(<FieldHelp>Helpful explanation.</FieldHelp>);
    const trigger = screen.getByRole('button', { name: 'More information' });
    expect(trigger).toBeInTheDocument();
  });

  it('renders the HelpCircle lucide icon inside the trigger', () => {
    const { container } = render(<FieldHelp>body</FieldHelp>);
    // lucide-react 1.x renames: HelpCircle outputs class "lucide-circle-question-mark"
    const svg = container.querySelector('svg[class*="circle-question-mark"]');
    expect(svg).not.toBeNull();
  });

  it('uses a custom label prop when provided', () => {
    render(<FieldHelp label="What is a source domain?">body</FieldHelp>);
    expect(screen.getByRole('button', { name: 'What is a source domain?' })).toBeInTheDocument();
  });

  it('does not render popover content until trigger is clicked', () => {
    render(<FieldHelp>secret help text</FieldHelp>);
    expect(screen.queryByText('secret help text')).not.toBeInTheDocument();
  });

  it('opens popover with children content on click', async () => {
    const user = userEvent.setup();
    render(<FieldHelp>The source domain is the platform you are migrating away from.</FieldHelp>);

    await user.click(screen.getByRole('button', { name: 'More information' }));

    expect(
      await screen.findByText(/The source domain is the platform you are migrating away from\./i),
    ).toBeInTheDocument();
  });

  it('closes popover on Escape key', async () => {
    const user = userEvent.setup();
    render(<FieldHelp>closable content</FieldHelp>);

    await user.click(screen.getByRole('button', { name: 'More information' }));
    expect(await screen.findByText('closable content')).toBeInTheDocument();

    await user.keyboard('{Escape}');

    // Radix removes the content from the DOM after close animation; use waitFor-style assertion
    await screen.findByRole('button', { name: 'More information' });
    expect(screen.queryByText('closable content')).not.toBeInTheDocument();
  });
});
