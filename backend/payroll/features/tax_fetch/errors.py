class AgentStopped(Exception):
    """The agent stopped on purpose. `code` says why; `screenshot` is a path or None.

    Codes: unknown_pan, wrong_password, account_locked, wrong_otp, otp_needed,
    rate_limited, session_expired, unexpected_screen, llm_unsure, llm_error,
    too_many_llm_steps, screen_changed, element_missing, browser_error, timeout,
    fy_not_available, captcha_rejected, captcha_needed, download_missing, file_check_failed,
    portal_unreachable, ais_access.
    """

    def __init__(self, code, message, screenshot=None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.screenshot = screenshot
