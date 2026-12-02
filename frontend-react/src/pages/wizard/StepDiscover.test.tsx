import { useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { StepDiscover } from './StepDiscover';
import { EMPTY_ASSIGN, type Method, type Discovery } from './useDiscovery';

vi.mock('@/components/Toast', () => ({ useToast: () => vi.fn() }));

function Example({ scanState = 'idle' }: { scanState?: Discovery['scanState'] }) {
  const [method, setMethod] = useState<Method>('onvif');
  const [assign, setAssign] = useState(EMPTY_ASSIGN);
  const disc: Discovery = { devices: [], scanState, scanJob: null, startScan: vi.fn(), scanAgain: vi.fn(), loadDevices: vi.fn() };
  return <StepDiscover method={method} setMethod={setMethod} cidr="" setCidr={vi.fn()} disc={disc}
    assign={assign} setAssign={setAssign} zones={[]} onAdded={vi.fn()} refreshCameras={vi.fn()}
    onDirectImport={vi.fn()} onProceed={vi.fn()} />;
}

describe('camera discovery', () => {
  it('shows registration details only for stream URLs', () => {
    render(<Example />);
    fireEvent.click(screen.getByRole('button', { name: /Enter an IP or stream URL/ }));
    const address = screen.getByLabelText('Camera IP or rtsp:// URL');
    fireEvent.change(address, { target: { value: '192.0.2.1' } });
    expect(screen.getByRole('button', { name: 'Find camera' })).toBeInTheDocument();
    expect(screen.queryByLabelText(/Lawful basis/)).not.toBeInTheDocument();
    fireEvent.change(address, { target: { value: 'rtsp://192.0.2.1/stream' } });
    expect(screen.getByRole('button', { name: 'Add camera' })).toBeInTheDocument();
    expect(screen.getByLabelText(/Lawful basis/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Recording/)).toHaveValue('true');
  });

  it('offers another scan when no cameras were found', () => {
    render(<Example scanState="done" />);
    expect(screen.getByText(/No cameras found/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Scan again' })).toBeInTheDocument();
  });
});
