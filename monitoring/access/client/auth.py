import httpx
from time import monotonic, sleep

class KeycloakClient:

    def __init__(self, base_url: str, client_id: str, realm: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.realm = realm
        self.access_token = None
        self.refresh_token = None
        self.expires_at = 0.0
        self.http_client = httpx.Client(timeout=10)

    def request_device_code(self) -> dict:
        url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/auth/device"
        data = {"client_id": self.client_id, "scope": "openid profile"}
        response = self.http_client.post(url=url, data=data)
        response.raise_for_status()
        dict_response = response.json()
        return dict_response

    def wait_for_authorization(self, device_data: dict, *, pause=None) -> bool:
        device_code = device_data["device_code"]
        expires_in = device_data["expires_in"]
        interval = device_data.get("interval", 5)
        deadline = monotonic() + expires_in
        url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/token"

        data = {
            "client_id": self.client_id,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }

        while monotonic() < deadline:
            (pause or sleep)(min(interval, max(0, deadline - monotonic())))
            if monotonic() >= deadline:
                return False

            response = self.http_client.post(url=url, data=data)
            if response.status_code == 400:
                error = response.json().get("error")
                if error == "authorization_pending":
                    continue
                if error == "slow_down":
                    interval += 5
                    continue
                if error in ("access_denied", "expired_token"):
                    return False

            response.raise_for_status()
            result = response.json()
            expires_at = monotonic() + result["expires_in"]
            self.access_token = result["access_token"]
            self.refresh_token = result.get("refresh_token")
            self.expires_at = expires_at
            return True

        return False

    def refresh_access_token(self) -> bool:
        if not self.refresh_token:
            return False

        url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/token"
        data = {
            "client_id": self.client_id,
            "refresh_token": self.refresh_token,
            "grant_type": "refresh_token",
        }
        response = self.http_client.post(url=url, data=data)

        if response.status_code == 400:
            error = response.json().get("error")
            if error == "invalid_grant":
                self.refresh_token = None
                self.access_token = None
                self.expires_at = 0.0
                return False

        response.raise_for_status()
        result = response.json()
        expires_at = monotonic() + result["expires_in"]
        self.access_token = result["access_token"]
        self.refresh_token = result.get("refresh_token", self.refresh_token)
        self.expires_at = expires_at
        return True

    def is_authenticated(self) -> bool:
        return bool(self.access_token) and monotonic() < self.expires_at

    def get_user_info(self) -> dict:
        if not self.is_authenticated() and not self.refresh_access_token():
            raise PermissionError("Login required")

        url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/userinfo"
        headers = {"Authorization": f"Bearer {self.access_token}"}
        response = self.http_client.get(url, headers=headers)
        if response.status_code == 401:
            self.access_token = None
            self.expires_at = 0.0
        response.raise_for_status()
        return response.json()

    def logout(self) -> None:
        try:
            if self.refresh_token:
                url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/logout"
                data = {
                    "client_id": self.client_id,
                    "refresh_token": self.refresh_token,
                }
                response = self.http_client.post(url, data=data)
                response.raise_for_status()
        finally:
            self.access_token = None
            self.refresh_token = None
            self.expires_at = 0.0

    def close(self) -> None:
        self.http_client.close()
