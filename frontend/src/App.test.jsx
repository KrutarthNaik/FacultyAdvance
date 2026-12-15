// Runtime validation coverage for the sign-in experience.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BrowserRouter } from 'react-router-dom'
import api from './api'
import App from './App'

vi.mock('./api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    defaults: { baseURL: '/api/' },
  },
}))

describe('sign-in experience', () => {
  afterEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    window.history.replaceState({}, '', '/')
  })

  it('shows the sign-in form and password recovery link to signed-out users', async () => {
    render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByRole('heading', { name: 'Sign in to your account' })).toBeVisible()
    expect(screen.getByLabelText('Username')).toBeRequired()
    expect(screen.getByLabelText('Password')).toBeRequired()
    expect(screen.getByRole('link', { name: 'Forgot password?' })).toHaveAttribute('href', '/reset-password')
    expect(screen.getByRole('link', { name: 'Continue with Google Workspace' })).toHaveAttribute(
      'href', '/api/auth/google/start/',
    )
  })

  it('exchanges the one-time Google sign-in ticket for a session', async () => {
    window.history.replaceState({}, '', '/sso/callback?ticket=temporary-ticket')
    api.post.mockResolvedValue({
      data: {
        access: 'access-token',
        refresh: 'refresh-token',
        user: { id: 8, username: 'faculty', role: 'FACULTY', first_name: 'Faculty' },
      },
    })
    api.get.mockRejectedValue(new Error('dashboard unavailable'))
    render(<BrowserRouter><App /></BrowserRouter>)

    await waitFor(() => expect(api.post).toHaveBeenCalledWith('auth/google/complete/', {
      ticket: 'temporary-ticket',
    }))
    await waitFor(() => expect(localStorage.getItem('access_token')).toBe('access-token'))
    expect(localStorage.getItem('refresh_token')).toBe('refresh-token')
  })

  it('displays the authentication error returned by the API', async () => {
    api.post.mockRejectedValue({
      response: { data: { detail: 'Verify your email address before signing in.' } },
    })
    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    await user.type(screen.getByLabelText('Username'), 'faculty.member')
    await user.type(screen.getByLabelText('Password'), 'not-a-real-password')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Verify your email address before signing in.',
    )
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('auth/token/', {
      username: 'faculty.member',
      password: 'not-a-real-password',
    }))
  })

  it('creates an empty appraisal policy draft for an administrator', async () => {
    localStorage.setItem('access_token', 'test-access-token')
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN' } })
      }
      if (url === 'policies/') return Promise.resolve({ data: { results: [] } })
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 7, name: 'Test period', is_active: true }] },
        })
      }
      return Promise.reject(new Error(`Unexpected API request: ${url}`))
    })
    api.post.mockResolvedValue({
      data: { id: 11, period: 7, version: 1, rules: {}, status: 'DRAFT' },
    })
    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    await user.click(await screen.findByRole('link', { name: 'Criteria' }))
    await user.click(await screen.findByRole('button', { name: 'New policy draft' }))

    expect(await screen.findByText('Draft created. Add policy rules and save before approval.')).toBeVisible()
    expect(api.post).toHaveBeenCalledWith('policies/', {
      period: 7,
      version: 1,
      rules: {},
    })
  })

  it('allows faculty to edit permitted profile fields, reloads persisted data, and keeps institutional fields read-only', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/profile')
    let persistedUser = {
      id: 3,
      username: 'faculty',
      email: 'faculty@example.edu',
      email_verified: true,
      first_name: 'Aarav',
      last_name: 'Shah',
      role: 'FACULTY',
      employee_code: 'FAC001',
      department: 'Computer Engineering',
      designation: 'Assistant Professor',
      phone: '+91 98765 00000',
      orcid_id: null,
      google_scholar_url: '',
    }
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { ...persistedUser } })
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    api.patch.mockImplementation((url, payload) => {
      persistedUser = { ...persistedUser, ...payload }
      return Promise.resolve({ data: { ...persistedUser } })
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByRole('heading', { name: 'My profile', level: 2 })).toBeVisible()
    expect(screen.getByLabelText('Department')).toHaveAttribute('readonly')
    expect(screen.getByLabelText('Account role')).toHaveAttribute('readonly')
    expect(screen.getByLabelText('Employee code')).toHaveAttribute('readonly')

    const firstNameInput = screen.getByLabelText(/First name/i)
    await user.clear(firstNameInput)
    await user.type(firstNameInput, 'Dr. Aarav')
    await user.type(screen.getByLabelText(/ORCID iD/i), '0000-0002-1825-0097')
    await user.click(screen.getByRole('button', { name: 'Save profile' }))

    expect(await screen.findByRole('status')).toHaveTextContent('Profile details saved.')
    expect(api.patch).toHaveBeenCalledWith('auth/me/', {
      first_name: 'Dr. Aarav',
      last_name: 'Shah',
      email: 'faculty@example.edu',
      phone: '+91 98765 00000',
      orcid_id: '0000-0002-1825-0097',
      google_scholar_url: '',
    })
    expect(screen.getByLabelText(/First name/i)).toHaveValue('Dr. Aarav')
  })

  it('displays field validation errors returned by the profile API', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/profile')
    api.get.mockResolvedValue({
      data: {
        id: 3,
        username: 'faculty',
        email: 'faculty@example.edu',
        email_verified: true,
        first_name: 'Aarav',
        last_name: 'Shah',
        role: 'FACULTY',
        department: 'Computer Engineering',
      },
    })
    api.patch.mockRejectedValue({
      response: {
        data: {
          orcid_id: ['Enter a valid ORCID iD in the format 0000-0002-1825-0097.'],
        },
      },
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    await screen.findByRole('heading', { name: 'My profile', level: 2 })
    await user.type(screen.getByLabelText(/ORCID iD/i), 'bad-id')
    await user.click(screen.getByRole('button', { name: 'Save profile' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Enter a valid ORCID iD in the format 0000-0002-1825-0097.',
    )
  })

  it('prepopulates the activity form for editing, handles validation errors, updates, and deletes with confirmation', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/activities')
    let records = [
      {
        id: 21,
        category: 'FDP',
        category_label: 'FDP / Workshop',
        title: 'Initial Workshop',
        description: 'Three-day workshop',
        activity_date: '2026-07-10',
        organizer: 'State University',
        authors: '',
        journal_or_venue: 'Main Auditorium',
        doi: '',
        role_or_level: 'Participant',
        verification_status: 'PENDING',
        is_locked: false,
        evidence: [],
      },
    ]

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'activities/') return Promise.resolve({ data: { results: [...records] } })
      if (url === 'submissions/') return Promise.resolve({ data: { results: [] } })
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 1, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    // First PATCH fails with a validation error, second succeeds
    api.patch
      .mockRejectedValueOnce({
        response: { data: { doi: ['Enter a valid DOI identifier.'] } },
      })
      .mockImplementationOnce((url, payload) => {
        records = records.map((item) => (item.id === 21 ? { ...item, ...payload } : item))
        return Promise.resolve({ data: records[0] })
      })

    api.delete.mockImplementation(() => {
      records = []
      return Promise.resolve({ status: 204 })
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByText('Initial Workshop')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Edit Initial Workshop' }))

    // Existing form is reused in edit mode and prepopulated
    expect(screen.getByRole('heading', { name: 'Edit activity', level: 3 })).toBeVisible()
    expect(screen.getByLabelText(/Title/i)).toHaveValue('Initial Workshop')
    expect(screen.getByLabelText(/Organizer \/ funding body/i)).toHaveValue('State University')
    expect(screen.getByLabelText(/Role \/ level/i)).toHaveValue('Participant')

    await user.type(screen.getByLabelText(/DOI/i), 'invalid-doi')
    await user.click(screen.getByRole('button', { name: 'Update activity' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter a valid DOI identifier.')

    const titleInput = screen.getByLabelText(/Title/i)
    await user.clear(titleInput)
    await user.type(titleInput, 'Updated AI Workshop')
    await user.clear(screen.getByLabelText(/DOI/i))
    await user.click(screen.getByRole('button', { name: 'Update activity' }))

    expect(await screen.findByRole('status')).toHaveTextContent('Activity updated successfully.')
    expect(await screen.findByText('Updated AI Workshop')).toBeVisible()

    // Delete with confirmation modal
    await user.click(screen.getByRole('button', { name: 'Delete Updated AI Workshop' }))
    expect(await screen.findByRole('dialog')).toHaveTextContent('Updated AI Workshop')
    await user.click(screen.getByRole('button', { name: 'Delete activity' }))

    await waitFor(() => expect(api.delete).toHaveBeenCalledWith('activities/21/'))
    expect(await screen.findByText('No activities yet')).toBeVisible()
  })

  it('blocks edit/delete when locked and enables edit/delete for revision-requested appraisals', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/activities')

    // Case 1: Revision requested on active period, while an older 2025 activity remains locked
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'activities/') {
        return Promise.resolve({
          data: {
            results: [
              { id: 31, category: 'PUBLICATION', category_label: 'Research publication', title: '2026 Revision Paper', activity_date: '2026-08-01', verification_status: 'PENDING', is_locked: false, evidence: [] },
              { id: 32, category: 'BOOK', category_label: 'Book / Chapter', title: '2025 Approved Book', activity_date: '2025-08-01', verification_status: 'VERIFIED', is_locked: true, evidence: [] },
            ],
          },
        })
      }
      if (url === 'submissions/') {
        return Promise.resolve({
          data: { results: [{ id: 5, period: 2, period_name: 'AY 2026-27', status: 'REVISION' }] },
        })
      }
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    const { unmount } = render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByText(/Revision requested by reviewer/i)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Add activity' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Edit 2026 Revision Paper' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Delete 2026 Revision Paper' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Edit 2025 Approved Book' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete 2025 Approved Book' })).not.toBeInTheDocument()
    unmount()

    // Case 2: Submitted / locked active appraisal disables add, edit, and delete
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'activities/') {
        return Promise.resolve({
          data: {
            results: [
              { id: 31, category: 'PUBLICATION', category_label: 'Research publication', title: '2026 Submitted Paper', activity_date: '2026-08-01', verification_status: 'VERIFIED', is_locked: true, evidence: [] },
            ],
          },
        })
      }
      if (url === 'submissions/') {
        return Promise.resolve({
          data: { results: [{ id: 5, period: 2, period_name: 'AY 2026-27', status: 'SUBMITTED' }] },
        })
      }
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    render(<BrowserRouter><App /></BrowserRouter>)
    expect(await screen.findByText('2026 Submitted Paper')).toBeVisible()
    expect(screen.getByRole('button', { name: /Activities locked/i })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Edit 2026 Submitted Paper/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete 2026 Submitted Paper/i })).not.toBeInTheDocument()
  })

  it('displays all attached evidence files with file types and opens secure preview', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/activities')
    const originalCreateObjectURL = URL.createObjectURL
    const originalRevokeObjectURL = URL.revokeObjectURL
    URL.createObjectURL = vi.fn(() => 'blob:secure-preview-url')
    URL.revokeObjectURL = vi.fn()

    try {
      api.get.mockImplementation((url) => {
        if (url === 'auth/me/') {
          return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
        }
        if (url === 'activities/') {
          return Promise.resolve({
            data: {
              results: [
                {
                  id: 41,
                  category: 'PUBLICATION',
                  category_label: 'Research publication',
                  title: 'Multi-Evidence Paper',
                  activity_date: '2026-06-15',
                  verification_status: 'PENDING',
                  is_locked: false,
                  evidence: [
                    { id: 101, original_name: 'certificate.pdf', file_type: 'PDF', content_type: 'application/pdf', previewable: true },
                    { id: 102, original_name: 'conference_photo.png', file_type: 'PNG', content_type: 'image/png', previewable: true },
                  ],
                },
              ],
            },
          })
        }
        if (url === 'submissions/') return Promise.resolve({ data: { results: [] } })
        if (url === 'periods/') {
          return Promise.resolve({
            data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
          })
        }
        if (url === 'evidence/102/preview/') {
          return Promise.resolve({ data: new Blob(['png-bytes'], { type: 'image/png' }) })
        }
        return Promise.reject(new Error(`Unexpected GET ${url}`))
      })

      const user = userEvent.setup()
      render(<BrowserRouter><App /></BrowserRouter>)

      expect(await screen.findByText('certificate.pdf')).toBeVisible()
      expect(screen.getByText('conference_photo.png')).toBeVisible()
      expect(screen.getByText('PDF')).toBeVisible()
      expect(screen.getByText('PNG')).toBeVisible()

      await user.click(screen.getByRole('button', { name: 'Preview conference_photo.png' }))
      expect(await screen.findByRole('dialog', { name: 'Preview conference_photo.png' })).toBeVisible()
      await waitFor(() => expect(api.get).toHaveBeenCalledWith('evidence/102/preview/', { responseType: 'blob' }))
      expect(await screen.findByAltText('conference_photo.png')).toHaveAttribute('src', 'blob:secure-preview-url')

      await user.click(screen.getByRole('button', { name: 'Close preview' }))
      expect(screen.queryByRole('dialog', { name: 'Preview conference_photo.png' })).not.toBeInTheDocument()
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:secure-preview-url')
    } finally {
      URL.createObjectURL = originalCreateObjectURL
      URL.revokeObjectURL = originalRevokeObjectURL
    }
  })

  it('displays the notification center from dashboard, shows types/timestamps/links, and marks notifications read', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/')

    let notifications = [
      {
        id: 501,
        notification_type: 'ACTIVITY_VERIFICATION',
        type_label: 'Activity verification',
        message: 'Your activity "AI Conference Paper" was marked verified.',
        is_read: false,
        created_at: '2026-12-03T14:30:00Z',
        reference_type: 'activity',
        reference_id: 41,
        target_path: '/activities?activity=41',
        target_label: 'View activity',
      },
      {
        id: 502,
        notification_type: 'APPRAISAL_REVIEW',
        type_label: 'Appraisal decision',
        message: 'Your appraisal status changed to revision. Add workshop certificate.',
        is_read: false,
        created_at: '2026-12-03T15:00:00Z',
        reference_type: 'submission',
        reference_id: 9,
        target_path: '/appraisal?submission=9',
        target_label: 'View appraisal',
      },
      {
        id: 503,
        notification_type: 'GENERAL',
        type_label: 'General update',
        message: 'Welcome to the new academic cycle.',
        is_read: true,
        created_at: '2026-12-01T09:00:00Z',
        reference_type: null,
        reference_id: null,
        target_path: null,
        target_label: null,
      },
    ]

    api.get.mockImplementation((url, config) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'dashboard/') {
        return Promise.resolve({
          data: {
            role: 'FACULTY',
            activity_count: 2,
            verified_activities: 1,
            publication_count: 1,
            project_count: 0,
            latest_submission: { status: 'REVISION' },
            score: { total_score: '10.00' },
          },
        })
      }
      if (url === 'notifications/') {
        const filterParam = config?.params?.is_read
        const results = filterParam === 'false'
          ? notifications.filter((item) => !item.is_read)
          : filterParam === 'true'
            ? notifications.filter((item) => item.is_read)
            : [...notifications]
        return Promise.resolve({
          data: {
            count: results.length,
            next: null,
            previous: null,
            unread_count: notifications.filter((item) => !item.is_read).length,
            results,
          },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    api.post.mockImplementation((url) => {
      if (url === 'notifications/501/mark_read/') {
        notifications = notifications.map((item) => (item.id === 501 ? { ...item, is_read: true } : item))
        const updated = notifications.find((item) => item.id === 501)
        return Promise.resolve({
          data: { ...updated, unread_count: notifications.filter((item) => !item.is_read).length },
        })
      }
      if (url === 'notifications/mark_all_read/') {
        notifications = notifications.map((item) => ({ ...item, is_read: true }))
        return Promise.resolve({ data: { detail: 'All notifications marked as read.', unread_count: 0 } })
      }
      return Promise.reject(new Error(`Unexpected POST ${url}`))
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    // Accessible from main dashboard header with unread count (2 unread)
    const bellBtn = await screen.findByRole('button', { name: 'Notification center (2 unread)' })
    expect(bellBtn).toBeVisible()
    expect(await screen.findByText('Recent notifications')).toBeVisible()

    // Open topbar popover and navigate to full Notification center
    await user.click(bellBtn)
    const popover = await screen.findByRole('dialog', { name: 'Notification center' })
    expect(popover).toBeVisible()
    await user.click(screen.getByRole('link', { name: /Open all notifications/i }))

    expect(await screen.findByRole('heading', { name: 'Notification center', level: 2 })).toBeVisible()
    expect(screen.getByText('Activity verification')).toBeVisible()
    expect(screen.getByText('Appraisal decision')).toBeVisible()
    expect(screen.getByText('General update')).toBeVisible()

    // Valid references render links; null reference omits link
    expect(screen.getByRole('link', { name: /View activity/i })).toHaveAttribute('href', '/activities?activity=41')
    expect(screen.getByRole('link', { name: /View appraisal/i })).toHaveAttribute('href', '/appraisal?submission=9')
    expect(screen.getAllByRole('link', { name: /View activity|View appraisal/i })).toHaveLength(2)

    // Mark one notification as read -> unread count updates from 2 to 1
    const markReadButtons = screen.getAllByRole('button', { name: 'Mark as read' })
    expect(markReadButtons).toHaveLength(2)
    await user.click(markReadButtons[0])
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('notifications/501/mark_read/'))
    expect(await screen.findByRole('button', { name: 'Notification center (1 unread)' })).toBeVisible()

    // Mark all remaining notifications as read -> unread count drops to 0
    await user.click(screen.getByRole('button', { name: /Mark all read \(1\)/i }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('notifications/mark_all_read/'))
    expect(await screen.findByRole('button', { name: 'Notification center' })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Mark as read' })).not.toBeInTheDocument()
  })

  it('displays prominent latest decision, previous revision requests, timestamps, and chronological timeline', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/appraisal')

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'score/') {
        return Promise.resolve({
          data: {
            total_score: '25.00',
            policy: { configured: true, name: 'AY 2026-27', version: 1 },
            breakdown: [{ category: 'PUBLICATION', label: 'Research publication', verified_count: 2, points_per_item: '10', subtotal: '20' }],
            note: 'Only verified activities are included.',
          },
        })
      }
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
        })
      }
      if (url === 'submissions/') {
        return Promise.resolve({
          data: {
            results: [
              {
                id: 14,
                period: 2,
                period_name: 'AY 2026-27',
                status: 'APPROVED',
                total_score: '25.00',
                faculty_statement: 'Added missing workshop certificate.',
                submitted_at: '2026-12-01T10:00:00Z',
                snapshots: [
                  { id: 1, version_number: 1, total_score: '20.00', faculty_statement: 'Initial annual summary.', created_at: '2026-12-01T10:00:00Z' },
                  { id: 2, version_number: 2, total_score: '25.00', faculty_statement: 'Added missing workshop certificate.', created_at: '2026-12-02T14:00:00Z' },
                ],
                reviews: [
                  {
                    id: 92,
                    reviewer_name: 'Dr. Meera Nair',
                    reviewer_role: 'HOD / Reviewer',
                    decision: 'APPROVED',
                    decision_label: 'Approved',
                    comments: 'All supporting documents verified. Approved.',
                    created_at: '2026-12-03T11:30:00Z',
                  },
                  {
                    id: 91,
                    reviewer_name: 'Dr. Meera Nair',
                    reviewer_role: 'HOD / Reviewer',
                    decision: 'REVISION',
                    decision_label: 'Revision requested',
                    comments: 'Please attach the signed FDP participation certificate.',
                    created_at: '2026-12-01T16:15:00Z',
                  },
                ],
              },
            ],
          },
        })
      }
      if (url === 'notifications/') {
        return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    render(<BrowserRouter><App /></BrowserRouter>)

    const latestRegion = await screen.findByRole('region', { name: 'Latest reviewer decision' })
    expect(latestRegion).toBeVisible()
    expect(latestRegion).toHaveTextContent('Dr. Meera Nair')
    expect(latestRegion).toHaveTextContent('All supporting documents verified. Approved.')

    const historySection = screen.getByRole('region', { name: 'Review history for AY 2026-27' })
    expect(historySection).toHaveTextContent('Initial appraisal submitted')
    expect(historySection).toHaveTextContent('Revision requested (#1)')
    expect(historySection).toHaveTextContent('Previous revision request')
    expect(historySection).toHaveTextContent('Please attach the signed FDP participation certificate.')
    expect(historySection).toHaveTextContent('Revised appraisal resubmitted (v2)')
    expect(historySection).toHaveTextContent('Latest decision')
  })

  it('shows actionable revision instructions and reviewer comment when appraisal is revision-requested', async () => {
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/appraisal')

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      }
      if (url === 'score/') {
        return Promise.resolve({
          data: { total_score: '10.00', policy: { configured: true }, breakdown: [] },
        })
      }
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] },
        })
      }
      if (url === 'submissions/') {
        return Promise.resolve({
          data: {
            results: [
              {
                id: 19,
                period: 2,
                period_name: 'AY 2026-27',
                status: 'REVISION',
                total_score: '10.00',
                submitted_at: '2026-12-01T10:00:00Z',
                snapshots: [{ id: 1, version_number: 1, total_score: '10.00', faculty_statement: 'Initial', created_at: '2026-12-01T10:00:00Z' }],
                reviews: [
                  {
                    id: 105,
                    reviewer_name: 'Prof. Kulkarni',
                    reviewer_role: 'HOD / Reviewer',
                    decision: 'REVISION',
                    decision_label: 'Revision requested',
                    comments: 'Upload DOI proof for the 2026 journal paper.',
                    created_at: '2026-12-03T09:45:00Z',
                  },
                ],
              },
            ],
          },
        })
      }
      if (url === 'notifications/') {
        return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    render(<BrowserRouter><App /></BrowserRouter>)

    const alertBox = await screen.findByRole('alert')
    expect(alertBox).toHaveTextContent('Revision requested — action required')
    expect(alertBox).toHaveTextContent('Prof. Kulkarni')
    expect(alertBox).toHaveTextContent('Upload DOI proof for the 2026 journal paper.')
    expect(screen.getByRole('link', { name: /Update my activities/i })).toHaveAttribute('href', '/activities')
    expect(screen.getByRole('button', { name: /Resubmit appraisal for review/i })).toBeEnabled()
  })

  it('lets an administrator list/search accounts, reassign a department, and view periods and criteria', async () => {
    localStorage.setItem('access_token', 'admin-token')
    window.history.replaceState({}, '', '/administration')
    const facultyRows = [
      { id: 7, username: 'zoya', first_name: 'Zoya', last_name: 'Khan', employee_code: 'F007', email: 'zoya@example.edu', department: 'Physics', designation: 'Lecturer' },
    ]
    api.get.mockImplementation((url, config) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN', first_name: 'Uma' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'users/') {
        const role = config?.params?.role
        if (role === 'HOD') {
          return Promise.resolve({ data: { count: 1, next: null, previous: null, results: [{ id: 9, username: 'drhod', first_name: 'Hari', last_name: 'Om', employee_code: 'H009', email: 'h@example.edu', department: 'Chemistry' }] } })
        }
        return Promise.resolve({ data: { count: 1, next: null, previous: null, results: facultyRows } })
      }
      if (url === 'periods/') {
        return Promise.resolve({ data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] } })
      }
      if (url === 'criteria/') {
        return Promise.resolve({ data: { results: [{ id: 1, category: 'PUBLICATION', category_label: 'Research publication', points_per_item: '10.00', description: 'Peer reviewed', is_enabled: true }] } })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    api.patch.mockResolvedValue({ data: { ...facultyRows[0], department: 'Mathematics' } })
    api.post.mockResolvedValue({ data: { id: 3 } })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByRole('heading', { name: 'University administration', level: 2 })).toBeVisible()
    expect(await screen.findByText('Zoya Khan')).toBeVisible()
    expect(api.get).toHaveBeenCalledWith('users/', { params: { role: 'FACULTY', search: undefined, page: 1, ordering: 'first_name' } })

    // Search is sent to the existing users API
    await user.type(screen.getByLabelText('Search faculty accounts'), 'Zoya')
    await user.click(screen.getByRole('button', { name: 'Search' }))
    await waitFor(() => expect(api.get).toHaveBeenCalledWith('users/', { params: { role: 'FACULTY', search: 'Zoya', page: 1, ordering: 'first_name' } }))

    // Department assignment through PATCH /users/{id}/
    await user.click(screen.getByRole('button', { name: 'Change department for zoya' }))
    const deptInput = screen.getByLabelText('Department for zoya')
    await user.clear(deptInput)
    await user.type(deptInput, 'Mathematics')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith('users/7/', { department: 'Mathematics' }))
    expect(await screen.findByText(/updated to Mathematics/i)).toBeVisible()

    // HOD tab
    await user.click(screen.getByRole('tab', { name: 'HOD accounts' }))
    expect(await screen.findByText('Hari Om')).toBeVisible()

    // Periods tab: list, create
    await user.click(screen.getByRole('tab', { name: 'Appraisal periods' }))
    expect(await screen.findByText('AY 2026-27')).toBeVisible()
    await user.click(screen.getByRole('button', { name: /New period/i }))
    await user.type(screen.getByLabelText('Period name'), 'AY 2027-28')
    await user.type(screen.getByLabelText('Start date'), '2027-04-01')
    await user.type(screen.getByLabelText('End date'), '2028-03-31')
    await user.click(screen.getByRole('button', { name: 'Create period' }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('periods/', { name: 'AY 2027-28', start_date: '2027-04-01', end_date: '2028-03-31' }))

    // Criteria tab
    await user.click(screen.getByRole('tab', { name: 'Appraisal criteria' }))
    expect(await screen.findByText('Research publication')).toBeVisible()
  })

  it('hides administration from faculty and HOD users and redirects direct visits', async () => {
    for (const role of ['FACULTY', 'HOD']) {
      localStorage.setItem('access_token', 'token')
      window.history.replaceState({}, '', '/administration')
      api.get.mockImplementation((url) => {
        if (url === 'auth/me/') return Promise.resolve({ data: { id: 5, username: 'person', role, first_name: 'Pat' } })
        if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
        if (url === 'dashboard/') return Promise.resolve({ data: { role, activity_count: 0, verified_activities: 0, publication_count: 0, project_count: 0, faculty_count: 0, submission_count: 0, pending_count: 0, approved_count: 0, score: { total_score: '0' } } })
        return Promise.reject(new Error(`Unexpected GET ${url}`))
      })
      const { unmount } = render(<BrowserRouter><App /></BrowserRouter>)
      expect(await screen.findByText(/Good to see you/i)).toBeVisible()
      expect(screen.queryByRole('link', { name: 'Administration' })).not.toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'University administration' })).not.toBeInTheDocument()
      expect(api.get).not.toHaveBeenCalledWith('users/', expect.anything())
      unmount()
      vi.clearAllMocks()
    }
  })

  it('validates configurable category criteria, publishes to active period, and displays capped breakdown', async () => {
    localStorage.setItem('access_token', 'admin-token')
    window.history.replaceState({}, '', '/administration')

    let criteriaRows = [
      { id: 1, category: 'PUBLICATION', category_label: 'Research publication', points_per_item: '10.00', max_points: '25.00', description: 'Peer-reviewed', is_enabled: true },
    ]

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN', first_name: 'Uma' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'users/') return Promise.resolve({ data: { count: 0, next: null, previous: null, results: [] } })
      if (url === 'criteria/') return Promise.resolve({ data: { results: criteriaRows } })
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    api.patch.mockImplementation((url, payload) => {
      criteriaRows = criteriaRows.map((c) => (c.id === 1 ? { ...c, ...payload } : c))
      return Promise.resolve({ data: criteriaRows[0] })
    })
    api.post.mockImplementation((url) => {
      if (url === 'criteria/apply_to_period/') return Promise.resolve({ data: { id: 4, version: 2, status: 'APPROVED' } })
      return Promise.reject(new Error(`Unexpected POST ${url}`))
    })

    const user = userEvent.setup()
    const { unmount } = render(<BrowserRouter><App /></BrowserRouter>)

    await user.click(await screen.findByRole('tab', { name: 'Appraisal criteria' }))
    expect(await screen.findByText('Research publication')).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Configure Research publication' }))
    const ptsInput = screen.getByLabelText('Points per item for Research publication')
    const maxInput = screen.getByLabelText('Maximum score for Research publication')

    // Invalid: max_points < points_per_item shows validation error
    await user.clear(ptsInput)
    await user.type(ptsInput, '20')
    await user.clear(maxInput)
    await user.type(maxInput, '10')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/cannot be less than points per item/i)

    // Valid cap >= points_per_item saves and publishes
    await user.clear(maxInput)
    await user.type(maxInput, '40')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith('criteria/1/', {
      category: 'PUBLICATION',
      points_per_item: 20,
      max_points: 40,
      description: 'Peer-reviewed',
      is_enabled: true,
    }))

    expect(screen.queryByRole('button', { name: 'Publish to active period' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Manage policies/i })).toHaveAttribute('href', '/criteria')
    unmount()

    // Faculty score breakdown displays per-item points, category max cap, and capped indicator
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/appraisal')
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY', first_name: 'Aarav' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'periods/') return Promise.resolve({ data: { results: [{ id: 2, name: 'AY 2026-27', start_date: '2026-04-01', end_date: '2027-03-31', is_active: true }] } })
      if (url === 'submissions/') return Promise.resolve({ data: { results: [] } })
      if (url === 'score/') {
        return Promise.resolve({
          data: {
            total_score: '25',
            policy: { configured: true, name: 'AY 2026-27', version: 2 },
            breakdown: [
              { category: 'PUBLICATION', label: 'Research publication', verified_count: 3, points_per_item: '10', raw_subtotal: '30', max_points: '25', is_capped: true, is_enabled: true, subtotal: '25' },
              { category: 'SEMINAR', label: 'Seminar / Conference', verified_count: 1, points_per_item: '0', raw_subtotal: '0', max_points: null, is_capped: false, is_enabled: false, subtotal: '0' },
            ],
          },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    render(<BrowserRouter><App /></BrowserRouter>)
    expect(await screen.findByText('Capped at 25')).toBeVisible()
    expect(screen.getByText('Disabled')).toBeVisible()
    expect(screen.getByText('25 pts')).toBeVisible()
  })

  it('renders institutional analytics, enforces department scope UI, and exports CSV and consolidated PDF', async () => {
    const originalCreateObjectURL = URL.createObjectURL
    const originalRevokeObjectURL = URL.revokeObjectURL
    URL.createObjectURL = vi.fn(() => 'blob:report-download')
    URL.revokeObjectURL = vi.fn()

    try {
      // 1. Admin gets university-wide analytics, department filter, CSV & consolidated PDF exports
      localStorage.setItem('access_token', 'admin-token')
      window.history.replaceState({}, '', '/reports')
      api.get.mockImplementation((url) => {
        if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN', first_name: 'Uma' } })
        if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
        if (url === 'periods/') return Promise.resolve({ data: { results: [{ id: 2, name: 'AY 2026-27', is_active: true }] } })
        if (url === 'dashboard/') {
          return Promise.resolve({
            data: {
              role: 'ADMIN',
              scope: 'university',
              available_departments: ['Chemistry', 'Physics'],
              faculty_count: 5,
              submission_count: 4,
              status_counts: { total: 4, submitted: 1, under_review: 0, revision: 1, pending: 2, approved: 1, rejected: 1 },
              score_summary: { total_score: '65', average_score: '16.25' },
              department_stats: [
                { department: 'Chemistry', faculty_count: 2, submission_count: 2, pending_count: 1, revision_count: 0, approved_count: 0, rejected_count: 1, average_score: '7.5' },
                { department: 'Physics', faculty_count: 3, submission_count: 2, pending_count: 1, revision_count: 1, approved_count: 1, rejected_count: 0, average_score: '25' },
              ],
              category_breakdown: [
                { category: 'PUBLICATION', label: 'Research publication', verified_count: 4, total_points: '35', share_percent: 53.8 },
              ],
            },
          })
        }
        if (url === 'submissions/export_csv/') return Promise.resolve({ data: new Blob(['id,code'], { type: 'text/csv' }) })
        if (url === 'submissions/consolidated_pdf/') return Promise.resolve({ data: new Blob(['%PDF-1.4'], { type: 'application/pdf' }) })
        return Promise.reject(new Error(`Unexpected GET ${url}`))
      })

      const user = userEvent.setup()
      const { unmount } = render(<BrowserRouter><App /></BrowserRouter>)

      expect(await screen.findByRole('heading', { name: 'Institutional analytics & reports', level: 2 })).toBeVisible()
      expect(await screen.findByText('35 pts')).toBeVisible()
      expect(screen.getByLabelText('Filter by department')).toBeVisible()

      await user.selectOptions(screen.getByLabelText('Filter by department'), 'Physics')
      await waitFor(() => expect(api.get).toHaveBeenCalledWith('dashboard/', { params: { department: 'Physics' } }))

      await user.click(screen.getByRole('button', { name: /Export CSV/i }))
      await waitFor(() => expect(api.get).toHaveBeenCalledWith('submissions/export_csv/', {
        params: { department: 'Physics' },
        responseType: 'blob',
      }))

      await user.click(screen.getByRole('button', { name: /Consolidated PDF/i }))
      await waitFor(() => expect(api.get).toHaveBeenCalledWith('submissions/consolidated_pdf/', {
        params: { department: 'Physics' },
        responseType: 'blob',
      }))
      unmount()

      // 2. HOD sees department-scoped view without cross-department dropdown
      vi.clearAllMocks()
      localStorage.setItem('access_token', 'hod-token')
      window.history.replaceState({}, '', '/reports')
      api.get.mockImplementation((url) => {
        if (url === 'auth/me/') return Promise.resolve({ data: { id: 2, username: 'hod', role: 'HOD', department: 'Physics', first_name: 'Hari' } })
        if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
        if (url === 'periods/') return Promise.resolve({ data: { results: [] } })
        if (url === 'dashboard/') {
          return Promise.resolve({
            data: {
              role: 'HOD',
              scope: 'department',
              scope_department: 'Physics',
              faculty_count: 3,
              submission_count: 2,
              status_counts: { total: 2, submitted: 0, under_review: 0, revision: 1, pending: 1, approved: 1, rejected: 0 },
              score_summary: { total_score: '50', average_score: '25' },
              department_stats: [{ department: 'Physics', faculty_count: 3, submission_count: 2, pending_count: 1, revision_count: 1, approved_count: 1, rejected_count: 0, average_score: '25' }],
              category_breakdown: [],
            },
          })
        }
        return Promise.reject(new Error(`Unexpected GET ${url}`))
      })

      render(<BrowserRouter><App /></BrowserRouter>)
      expect(await screen.findByRole('heading', { name: 'Department analytics & reports', level: 2 })).toBeVisible()
      expect(screen.queryByLabelText('Filter by department')).not.toBeInTheDocument()
      expect(screen.getByLabelText('Scoped department')).toHaveTextContent('Department: Physics')
    } finally {
      URL.createObjectURL = originalCreateObjectURL
      URL.revokeObjectURL = originalRevokeObjectURL
    }
  })

  it('resolves relative proxy and explicit deployment API base URLs accurately', async () => {
    const { resolveApiBaseUrl } = await vi.importActual('./api')
    expect(resolveApiBaseUrl('')).toBe('/api/')
    expect(resolveApiBaseUrl(undefined)).toBe('/api/')
    expect(resolveApiBaseUrl('http://127.0.0.1:8001/api/', true)).toBe('/api/')
    expect(resolveApiBaseUrl('http://localhost:8001/api/', true)).toBe('/api/')
    expect(resolveApiBaseUrl('http://127.0.0.1:8001/api/', false)).toBe('http://127.0.0.1:8001/api/')
    expect(resolveApiBaseUrl('https://api.university.edu', false)).toBe('https://api.university.edu/api/')
    expect(resolveApiBaseUrl('https://api.university.edu/api', false)).toBe('https://api.university.edu/api/')
    expect(resolveApiBaseUrl('https://api.university.edu/api/', false)).toBe('https://api.university.edu/api/')
  })

  it('handles valid registration and distinguishes connectivity, CORS, validation, and server errors', async () => {
    window.history.replaceState({}, '', '/register')
    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    await user.type(screen.getByLabelText('First name'), 'Asha')
    await user.type(screen.getByLabelText('Last name'), 'Patel')
    await user.type(screen.getByLabelText('Username'), 'asha_patel')
    await user.type(screen.getByLabelText('Official email'), 'asha.patel@university.edu')
    await user.type(screen.getByLabelText('Employee code'), 'FAC808')
    await user.type(screen.getByLabelText('Department'), 'Computer Engineering')
    await user.type(screen.getByLabelText('Designation'), 'Assistant Professor')
    await user.type(screen.getByLabelText(/Password/i), 'FacultyStrongPass123!')

    const submitBtn = () => screen.getByRole('button', { name: /Create account/i })

    // 1. Valid registration
    api.post.mockResolvedValueOnce({
      data: { detail: 'Account created. Check your email to verify the address before signing in.' },
    })
    await user.click(submitBtn())
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Account created. Check your email to verify the address before signing in.',
    )
    expect(api.post).toHaveBeenCalledWith('auth/register/', expect.objectContaining({
      username: 'asha_patel',
      email: 'asha.patel@university.edu',
      employee_code: 'FAC808',
      department: 'Computer Engineering',
    }))

    // 2. Backend unavailable (502 proxy error)
    api.post.mockRejectedValueOnce({
      response: {
        status: 502,
        data: {
          detail: 'Registration and API backend is unreachable. Start the FacultyAdvance Django server and try again.',
          code: 'backend_unavailable',
        },
      },
    })
    await user.click(submitBtn())
    expect(await screen.findByRole('alert')).toHaveTextContent('backend is unreachable')

    // 3. Same-origin network failure vs Cross-origin CORS / connection refused error
    api.post.mockRejectedValueOnce({ message: 'Network Error' })
    await user.click(submitBtn())
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not connect to the registration service')

    api.defaults.baseURL = 'http://127.0.0.1:8000/api/'
    try {
      api.post.mockRejectedValueOnce({ message: 'Network Error' })
      await user.click(submitBtn())
      expect(await screen.findByRole('alert')).toHaveTextContent('blocked by CORS')
    } finally {
      api.defaults.baseURL = '/api/'
    }

    // 4. Existing username, existing email, invalid password, and non-JSON 500 server error
    const errorCases = [
      {
        rejection: { response: { status: 400, data: { username: ['A user with that username already exists.'] } } },
        expected: 'Username unavailable: A user with that username already exists.',
      },
      {
        rejection: { response: { status: 400, data: { email: ['An account with this email address already exists.'] } } },
        expected: 'Email already registered: An account with this email address already exists.',
      },
      {
        rejection: { response: { status: 400, data: { password: ['This password is too common.'] } } },
        expected: 'Invalid password: This password is too common.',
      },
      {
        rejection: { response: { status: 500, data: '<html><body>Internal traceback</body></html>' } },
        expected: 'A server error occurred while creating your account. Please try again later or contact your administrator.',
      },
    ]

    for (const testCase of errorCases) {
      api.post.mockRejectedValueOnce(testCase.rejection)
      await user.click(submitBtn())
      const alert = await screen.findByRole('alert')
      expect(alert).toHaveTextContent(testCase.expected)
      expect(alert.textContent).not.toContain('<html>')
    }
  })

  it('shows remaining attempts, enforces live 30s cooldown countdown, respects Retry-After, preserves inputs, and syncs across refresh', async () => {
    vi.useFakeTimers()
    try {
      // 1. Initial load fetches backend status (no cooldown)
      window.history.replaceState({}, '', '/register')
      api.get.mockResolvedValueOnce({ data: { cooldown_active: false, retry_after: 0, remaining_attempts: 3 } })
      const view1 = render(<BrowserRouter><App /></BrowserRouter>)
      await act(async () => { await Promise.resolve() })

      fireEvent.change(screen.getByLabelText('First name'), { target: { value: 'Asha' } })
      fireEvent.change(screen.getByLabelText('Last name'), { target: { value: 'Patel' } })
      fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'asha_patel' } })
      fireEvent.change(screen.getByLabelText('Official email'), { target: { value: 'asha@university.edu' } })
      fireEvent.change(screen.getByLabelText('Employee code'), { target: { value: 'FAC808' } })
      fireEvent.change(screen.getByLabelText('Department'), { target: { value: 'Physics' } })
      fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'short' } })

      const submitForm = () => fireEvent.submit(screen.getByRole('button', { name: /Create account|Creating account|Try again/i }).closest('form'))

      // Attempt 1 & 2 failed -> remaining attempts shown, inputs preserved
      api.post.mockRejectedValueOnce({
        response: { status: 400, data: { password: ['Ensure this field has at least 12 characters.'], remaining_attempts: 2, cooldown_active: false } },
      })
      await act(async () => { submitForm(); await Promise.resolve() })
      expect(screen.getByRole('alert')).toHaveTextContent('2 attempts remaining.')
      expect(screen.getByLabelText('Username')).toHaveValue('asha_patel')

      api.post.mockRejectedValueOnce({
        response: { status: 400, data: { password: ['Ensure this field has at least 12 characters.'], remaining_attempts: 1, cooldown_active: false } },
      })
      await act(async () => { submitForm(); await Promise.resolve() })
      expect(screen.getByRole('alert')).toHaveTextContent('1 attempt remaining.')

      // Duplicate submission prevented while request is in flight
      let resolvePending
      api.post.mockImplementationOnce(() => new Promise((resolve) => { resolvePending = resolve }))
      await act(async () => { submitForm() })
      await act(async () => { submitForm() })
      expect(api.post).toHaveBeenCalledTimes(3)
      await act(async () => {
        resolvePending({ data: { detail: 'temporary' } })
        await Promise.resolve()
      })

      // 3rd failed attempt triggers 30s cooldown and disables Create account button
      api.post.mockRejectedValueOnce({
        response: {
          status: 400,
          headers: { 'retry-after': '30' },
          data: {
            password: ['Ensure this field has at least 12 characters.'],
            remaining_attempts: 0,
            cooldown_active: true,
            retry_after: 30,
          },
        },
      })
      await act(async () => { submitForm(); await Promise.resolve() })
      expect(screen.getByRole('alert')).toHaveTextContent('Too many registration attempts. Please try again in 30 seconds.')
      expect(screen.getByRole('button', { name: /Try again in 30s/i })).toBeDisabled()
      expect(screen.getByLabelText('Username')).toHaveValue('asha_patel')

      // Countdown updates every second and automatically enables when expired
      await act(async () => { vi.advanceTimersByTime(1000) })
      expect(screen.getByRole('alert')).toHaveTextContent('Too many registration attempts. Please try again in 29 seconds.')
      await act(async () => { vi.advanceTimersByTime(29000) })
      expect(screen.getByRole('button', { name: /Create account/i })).toBeEnabled()
      view1.unmount()

      // 2. Refresh restores authoritative backend cooldown
      api.get.mockResolvedValueOnce({
        data: { cooldown_active: true, retry_after: 18 },
        headers: { 'retry-after': '18' },
      })
      const view2 = render(<BrowserRouter><App /></BrowserRouter>)
      await act(async () => { await Promise.resolve() })
      expect(screen.getByRole('alert')).toHaveTextContent('Too many registration attempts. Please try again in 18 seconds.')
      expect(screen.getByRole('button', { name: /Try again in 18s/i })).toBeDisabled()
      view2.unmount()

      // 3. Uses server-provided Retry-After (e.g. 45s) on HTTP 429
      api.get.mockResolvedValueOnce({ data: { cooldown_active: false, retry_after: 0 } })
      render(<BrowserRouter><App /></BrowserRouter>)
      await act(async () => { await Promise.resolve() })
      api.post.mockRejectedValueOnce({
        response: {
          status: 429,
          headers: { 'retry-after': '45' },
          data: { detail: 'Too many registration attempts. Please try again in 45 seconds.' },
        },
      })
      await act(async () => { submitForm(); await Promise.resolve() })
      expect(screen.getByRole('alert')).toHaveTextContent('Too many registration attempts. Please try again in 45 seconds.')
      expect(screen.getByRole('button', { name: /Try again in 45s/i })).toBeDisabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('supports adding custom category EXTRA, catching malformed JSON, approving policy, and selecting EXTRA in activities', async () => {
    const baseRules = Object.fromEntries(
      ['PUBLICATION', 'BOOK', 'SEMINAR', 'FDP', 'PROJECT', 'TEACHING', 'PATENT', 'AWARD', 'SERVICE', 'OTHER'].map(
        (cat) => [cat, { points_per_item: 5, max_points: null, is_enabled: true }],
      ),
    )

    // 1. Admin views active period summary & lifecycle indicators, adds EXTRA, catches malformed JSON, confirms & approves
    localStorage.setItem('access_token', 'admin-token')
    window.history.replaceState({}, '', '/criteria')
    let policyList = [
      {
        id: 6,
        period: 8,
        period_name: 'Academic Year 2028-29',
        period_is_active: true,
        version: 1,
        status: 'APPROVED',
        is_active: true,
        activated_at: '2026-04-01T10:00:00Z',
        approved_by: 1,
        approved_by_name: 'University Admin',
        lifecycle_status: 'ACTIVE',
        submission_count: 1,
        rules: baseRules,
      },
      {
        id: 7,
        period: 8,
        period_name: 'Academic Year 2028-29',
        period_is_active: true,
        version: 2,
        status: 'DRAFT',
        is_active: false,
        lifecycle_status: 'DRAFT',
        rules: baseRules,
      },
    ]
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'periods/') {
        return Promise.resolve({
          data: { results: [{ id: 8, name: 'Academic Year 2028-29', start_date: '2028-04-01', end_date: '2029-03-31', is_active: true }] },
        })
      }
      if (url === 'policies/') {
        return Promise.resolve({ data: { results: policyList } })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    api.post.mockImplementation((url, payload) => {
      if (url === 'policies/6/revise/') {
        const rev = {
          id: 9,
          period: 8,
          period_name: 'Academic Year 2028-29',
          period_is_active: true,
          version: 3,
          parent_policy: 6,
          status: 'DRAFT',
          is_active: false,
          lifecycle_status: 'DRAFT',
          submission_count: 0,
          rules: baseRules,
        }
        policyList = [...policyList, rev]
        return Promise.resolve({ data: rev })
      }
      if (url === 'policies/7/approve/') {
        const updatedV2 = {
          id: 7,
          period: 8,
          period_name: 'Academic Year 2028-29',
          period_is_active: true,
          version: 2,
          status: 'APPROVED',
          is_active: true,
          activated_at: '2026-04-02T10:00:00Z',
          approved_by: 1,
          approved_by_name: 'University Admin',
          lifecycle_status: 'ACTIVE',
          submission_count: 0,
          rules: payload.rules,
        }
        policyList = [
          { ...policyList[0], is_active: false, superseded_at: '2026-04-02T10:00:00Z', lifecycle_status: 'SUPERSEDED', submission_count: 1 },
          updatedV2,
        ]
        return Promise.resolve({ data: updatedV2 })
      }
      return Promise.reject(new Error(`Unexpected POST ${url}`))
    })
    api.delete.mockImplementation((url) => {
      if (url === 'policies/6/') {
        policyList = policyList.map((p) => (p.id === 6 ? { ...p, status: 'RETIRED', is_active: false, lifecycle_status: 'RETIRED' } : p))
        return Promise.resolve({ data: { action: 'archived', detail: 'Policy Version 1 was archived because existing appraisal submissions reference it.' } })
      }
      return Promise.reject(new Error(`Unexpected DELETE ${url}`))
    })

    const user = userEvent.setup()
    const { unmount } = render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByText('Current active period')).toBeVisible()
    expect(screen.getByText('Version 1')).toBeVisible()
    expect(screen.getByText('Active')).toBeVisible()

    // View opens read-only
    await user.click(screen.getByRole('button', { name: 'View policy v1' }))
    expect(screen.getByLabelText('Policy rules (JSON)')).toHaveAttribute('readonly')

    // Edit on draft v2 opens editable mode
    await user.click(screen.getByRole('button', { name: 'Edit policy v2' }))
    await user.type(screen.getByLabelText('Custom category code'), 'EXTRA')
    await user.type(screen.getByLabelText('Custom category label'), 'Extra Contribution')
    await user.click(screen.getByRole('button', { name: 'Add custom category' }))
    expect(await screen.findByText(/Added custom category "EXTRA"/i)).toBeVisible()

    // Malformed JSON shows validation alert instead of opening confirmation or calling approve endpoint
    const textarea = screen.getByLabelText('Policy rules (JSON)')
    fireEvent.change(textarea, { target: { value: '{malformed json' } })
    await user.click(screen.getByRole('button', { name: 'Approve & lock' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Policy rules must be valid JSON.')
    expect(api.post).not.toHaveBeenCalled()

    // Valid JSON with EXTRA opens confirmation modal and activates v2 while superseding v1
    const validRules = {
      ...baseRules,
      EXTRA: { label: 'Extra Contribution', points_per_item: 4, max_points: 8, is_enabled: true },
    }
    fireEvent.change(textarea, { target: { value: JSON.stringify(validRules, null, 2) } })
    await user.click(screen.getByRole('button', { name: 'Approve & lock' }))
    expect(await screen.findByText(/Approving this policy will make it effective for the current appraisal period and supersede the previously active policy/i)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Confirm approval' }))
    expect(await screen.findByText(/Policy Version 2 approved, locked, and activated for Academic Year 2028-29/i)).toBeVisible()
    expect(api.post).toHaveBeenCalledWith('policies/7/approve/', { rules: validRules })
    expect(await screen.findByText('Approved / Superseded')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Approve & lock' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('Policy rules (JSON)')).toHaveAttribute('readonly')

    // Edit on approved/superseded v1 calls revise endpoint
    await user.click(screen.getByRole('button', { name: 'Edit policy v1' }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('policies/6/revise/', {}))
    expect(await screen.findByText(/Created editable draft Version 3 from Version 1/i)).toBeVisible()

    // Delete on submission-referenced v1 opens archive confirmation and archives safely
    await user.click(screen.getByRole('button', { name: 'Delete policy v1' }))
    expect(await screen.findByText(/Archive Version 1\?/i)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Confirm archive' }))
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith('policies/6/', {
      data: { replacement_policy: null, confirm_no_effective_policy: false },
    }))
    expect(await screen.findByText(/Policy Version 1 was archived/i)).toBeVisible()
    unmount()

    // 2. Faculty sees dynamic EXTRA option in Activities category selector
    vi.clearAllMocks()
    localStorage.setItem('access_token', 'faculty-token')
    window.history.replaceState({}, '', '/activities')
    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 3, username: 'faculty', role: 'FACULTY' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'activities/') return Promise.resolve({ data: { results: [] } })
      if (url === 'submissions/') return Promise.resolve({ data: { results: [] } })
      if (url === 'periods/') return Promise.resolve({ data: { results: [{ id: 8, name: 'Academic Year 2028-29', is_active: true }] } })
      if (url === 'criteria/categories/') {
        return Promise.resolve({
          data: [
            { category: 'PUBLICATION', label: 'Research publication', is_custom: false },
            { category: 'EXTRA', label: 'Extra Contribution', is_custom: true },
          ],
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    render(<BrowserRouter><App /></BrowserRouter>)
    await user.click(await screen.findByRole('button', { name: /Add activity/i }))
    expect(await screen.findByRole('option', { name: 'Extra Contribution' })).toBeInTheDocument()
  })

  it('synchronizes period selector, missing-policy warnings, and double-click draft protection across Criteria and Periods', async () => {
    localStorage.setItem('access_token', 'admin-token')
    window.history.replaceState({}, '', '/administration')

    let periodList = [
      {
        id: 1,
        name: 'AY 2025-26',
        start_date: '2025-04-01',
        end_date: '2026-03-31',
        is_active: true,
        effective_policy_id: 10,
        effective_policy_version: 2,
        has_effective_policy: true,
        policy_warning: null,
      },
      {
        id: 2,
        name: 'AY 2026-27',
        start_date: '2026-04-01',
        end_date: '2027-03-31',
        is_active: false,
        effective_policy_id: null,
        effective_policy_version: null,
        has_effective_policy: false,
        policy_warning: 'No approved appraisal policy is configured for AY 2026-27. Create and approve one on the Criteria page.',
      },
    ]
    let policyList = [
      {
        id: 10,
        period: 1,
        period_name: 'AY 2025-26',
        period_is_active: true,
        version: 2,
        status: 'APPROVED',
        is_active: true,
        lifecycle_status: 'ACTIVE',
        rules: {},
      },
    ]

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'users/') return Promise.resolve({ data: { count: 0, results: [] } })
      if (url === 'periods/') return Promise.resolve({ data: { results: periodList } })
      if (url === 'policies/') return Promise.resolve({ data: { results: policyList } })
      if (url === 'criteria/') return Promise.resolve({ data: { results: [] } })
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    let resolveDraftPost
    api.post.mockImplementation((url, payload) => {
      if (url === 'periods/2/activate/') {
        periodList = [
          { ...periodList[0], is_active: false },
          { ...periodList[1], is_active: true },
        ]
        return Promise.resolve({ data: { ...periodList[1], already_active: false } })
      }
      if (url === 'policies/') {
        return new Promise((resolve) => {
          resolveDraftPost = () => {
            const created = {
              id: 25,
              period: payload.period,
              period_name: 'AY 2026-27',
              period_is_active: true,
              version: 1,
              status: 'DRAFT',
              is_active: false,
              lifecycle_status: 'DRAFT',
              rules: {},
            }
            policyList = [...policyList, created]
            resolve({ data: created })
          }
        })
      }
      return Promise.reject(new Error(`Unexpected POST ${url}`))
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    // Administration -> Periods tab: shows v2 for AY 2025-26 and No approved policy for AY 2026-27
    await user.click(await screen.findByRole('tab', { name: 'Appraisal periods' }))
    expect(await screen.findByText('v2')).toBeVisible()
    expect(screen.getByText('No approved policy')).toBeVisible()

    // Activate AY 2026-27 -> confirm activation modal -> displays missing-policy warning with link to /criteria?period=2
    await user.click(screen.getByRole('button', { name: 'Activate period AY 2026-27' }))
    expect(await screen.findByText(/Activate AY 2026-27\?/i)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Confirm activation' }))
    expect(await screen.findByText(/No approved appraisal policy is configured for AY 2026-27/i)).toBeVisible()
    const createPolicyLink = screen.getByRole('link', { name: /Create policy on Criteria page/i })
    expect(createPolicyLink).toHaveAttribute('href', '/criteria?period=2')

    // Navigate to Criteria page via the link -> selects AY 2026-27 and warns active period has no effective policy
    await user.click(createPolicyLink)
    const periodSelect = await screen.findByLabelText('Target appraisal period')
    expect(periodSelect).toHaveValue('2')
    expect(await screen.findByText(/has no approved effective policy yet/i)).toBeVisible()

    // Double-click New policy draft -> sends only one POST request while in flight
    const newDraftBtn = screen.getByRole('button', { name: 'New policy draft' })
    fireEvent.click(newDraftBtn)
    fireEvent.click(newDraftBtn)
    const policyPosts = api.post.mock.calls.filter(([u]) => u === 'policies/')
    expect(policyPosts).toHaveLength(1)
    expect(policyPosts[0][1]).toEqual({ period: 2, version: 1, rules: {} })

    await act(async () => {
      resolveDraftPost()
    })
    expect(await screen.findByText('Draft created. Add policy rules and save before approval.')).toBeVisible()
  })

  it('supports viewing, active/inactive editing with date warning, and safe delete/archive confirmation on Appraisal Periods tab', async () => {
    localStorage.setItem('access_token', 'admin-token')
    window.history.replaceState({}, '', '/administration')

    let periodList = [
      {
        id: 1,
        name: 'AY 2025-26',
        start_date: '2025-04-01',
        end_date: '2026-03-31',
        is_active: true,
        is_archived: false,
        submission_count: 2,
        policy_count: 1,
        effective_policy_id: 10,
        effective_policy_version: 2,
        has_effective_policy: true,
      },
      {
        id: 2,
        name: 'AY 2026-27',
        start_date: '2026-04-01',
        end_date: '2027-03-31',
        is_active: false,
        is_archived: false,
        submission_count: 0,
        policy_count: 0,
        effective_policy_id: null,
        effective_policy_version: null,
        has_effective_policy: false,
      },
    ]

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') return Promise.resolve({ data: { id: 1, username: 'admin', role: 'ADMIN' } })
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'users/') return Promise.resolve({ data: { count: 0, results: [] } })
      if (url === 'periods/') return Promise.resolve({ data: { results: periodList } })
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })
    api.patch.mockImplementation((url, payload) => {
      if (url === 'periods/1/') {
        periodList = periodList.map((item) => (item.id === 1 ? { ...item, ...payload } : item))
        return Promise.resolve({ data: periodList[0] })
      }
      return Promise.reject(new Error(`Unexpected PATCH ${url}`))
    })
    api.delete.mockImplementation((url, config) => {
      if (url === 'periods/2/') {
        periodList = periodList.filter((item) => item.id !== 2)
        return Promise.resolve({ data: { action: 'deleted', detail: 'Appraisal period "AY 2026-27" was permanently deleted.' } })
      }
      if (url === 'periods/1/') {
        expect(config?.data).toEqual({ replacement_period: null, confirm_no_active_period: true })
        periodList = periodList.map((item) => (item.id === 1 ? { ...item, is_active: false, is_archived: true } : item))
        return Promise.resolve({ data: { action: 'archived', detail: 'Appraisal period "AY 2025-26 Revised" was archived because existing submissions or policies reference it.' } })
      }
      return Promise.reject(new Error(`Unexpected DELETE ${url}`))
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    await user.click(await screen.findByRole('tab', { name: 'Appraisal periods' }))
    expect(await screen.findByText('AY 2025-26')).toBeVisible()
    expect(screen.getAllByRole('link', { name: 'Manage policies' })[0]).toHaveAttribute('href', '/criteria?period=1')

    // View details modal
    await user.click(screen.getByRole('button', { name: 'View period AY 2025-26' }))
    expect(await screen.findByText('APPRAISAL PERIOD DETAILS')).toBeVisible()
    expect(screen.getByText('2 submission(s) · 1 policy version(s)')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Close' }))

    // Edit active period with date change -> displays submission impact warning and saves
    await user.click(screen.getByRole('button', { name: 'Edit period AY 2025-26' }))
    const nameInput = screen.getByLabelText('Period name')
    await user.clear(nameInput)
    await user.type(nameInput, 'AY 2025-26 Revised')
    fireEvent.change(screen.getByLabelText('End date'), { target: { value: '2026-03-20' } })
    expect(await screen.findByText(/This period has 2 existing appraisal submission\(s\)\. Changing period dates/i)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Save period' }))
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith('periods/1/', {
      name: 'AY 2025-26 Revised',
      start_date: '2025-04-01',
      end_date: '2026-03-20',
    }))
    expect(await screen.findByText('AY 2025-26 Revised')).toBeVisible()

    // Delete unused inactive period -> confirms permanent deletion
    await user.click(screen.getByRole('button', { name: 'Delete period AY 2026-27' }))
    expect(await screen.findByText('Delete AY 2026-27?')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Confirm delete' }))
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith('periods/2/', {
      data: { replacement_period: null, confirm_no_active_period: false },
    }))
    expect(await screen.findByText(/AY 2026-27" was permanently deleted/i)).toBeVisible()

    // Archive active referenced period -> requires confirming no active period -> archives cleanly
    await user.click(screen.getByRole('button', { name: 'Delete period AY 2025-26 Revised' }))
    expect(await screen.findByText('Archive AY 2025-26 Revised?')).toBeVisible()
    const confirmArchiveBtn = screen.getByRole('button', { name: 'Confirm archive' })
    expect(confirmArchiveBtn).toBeDisabled()
    await user.click(screen.getByLabelText(/Confirm leaving no active appraisal period/i))
    expect(confirmArchiveBtn).toBeEnabled()
    await user.click(confirmArchiveBtn)
    expect(await screen.findByText(/was archived because existing submissions or policies reference it/i)).toBeVisible()
  })

  it('renders the redesigned Figma shell with tagline, breadcrumbs, role-scoped sidebar sections, and mobile menu toggle', async () => {
    localStorage.setItem('access_token', 'hod-token')
    window.history.replaceState({}, '', '/')

    api.get.mockImplementation((url) => {
      if (url === 'auth/me/') {
        return Promise.resolve({
          data: { id: 9, username: 'hod.cs', first_name: 'Ramesh', last_name: 'Verma', role: 'HOD', department: 'Computer Science' },
        })
      }
      if (url === 'notifications/') return Promise.resolve({ data: { count: 0, unread_count: 0, results: [] } })
      if (url === 'dashboard/') {
        return Promise.resolve({
          data: { role: 'HOD', faculty_count: 14, submission_count: 10, pending_count: 4, approved_count: 5, rejected_count: 1 },
        })
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`))
    })

    const user = userEvent.setup()
    render(<BrowserRouter><App /></BrowserRouter>)

    expect(await screen.findByText('Academic Excellence. Simplified.')).toBeVisible()
    expect(screen.getAllByText('REVIEW WORKSPACE')).toHaveLength(2)
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' })).toHaveTextContent('FacultyAdvance/REVIEW WORKSPACE/Overview')
    expect(screen.queryByRole('link', { name: 'Administration' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Criteria' })).not.toBeInTheDocument()

    const menuBtn = screen.getByRole('button', { name: 'Toggle navigation menu' })
    expect(menuBtn).toHaveAttribute('aria-expanded', 'false')
    await user.click(menuBtn)
    expect(menuBtn).toHaveAttribute('aria-expanded', 'true')
  })

  it('persists rotated refresh tokens and deduplicates concurrent 401 refresh calls', async () => {
    const axiosModule = await vi.importActual('axios')
    const axiosDefault = axiosModule.default
    const { default: realApi } = await vi.importActual('./api')

    localStorage.setItem('access_token', 'expired-access')
    localStorage.setItem('refresh_token', 'refresh-v1')

    const originalAdapter = realApi.defaults.adapter
    let attemptCount = 0
    realApi.defaults.adapter = async (config) => {
      attemptCount += 1
      if (config.headers?.Authorization === 'Bearer access-v2') {
        return { data: { ok: true, url: config.url }, status: 200, statusText: 'OK', headers: {}, config }
      }
      const err = new Error('Unauthorized')
      err.config = config
      err.response = { status: 401, data: { detail: 'Token expired' }, headers: {}, config }
      throw err
    }

    const postSpy = vi.spyOn(axiosDefault, 'post').mockResolvedValueOnce({
      data: { access: 'access-v2', refresh: 'refresh-v2' },
    })

    try {
      const [r1, r2] = await Promise.all([realApi.get('dashboard/'), realApi.get('notifications/')])
      expect(r1.data.ok).toBe(true)
      expect(r2.data.ok).toBe(true)
      expect(postSpy).toHaveBeenCalledTimes(1)
      expect(postSpy).toHaveBeenCalledWith(
        '/api/auth/token/refresh/',
        { refresh: 'refresh-v1' },
        { timeout: 15000 },
      )
      expect(localStorage.getItem('access_token')).toBe('access-v2')
      expect(localStorage.getItem('refresh_token')).toBe('refresh-v2')
      expect(attemptCount).toBe(4)
    } finally {
      postSpy.mockRestore()
      realApi.defaults.adapter = originalAdapter
    }
  })
})
