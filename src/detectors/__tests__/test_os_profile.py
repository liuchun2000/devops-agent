from __future__ import annotations

import unittest

from src.detectors.os_profile import normalize_os_profile, parse_os_release


class OsProfileTestCase(unittest.TestCase):
    def test_parse_os_release_handles_quotes_and_comments(self) -> None:
        parsed = parse_os_release(
            'NAME="Ubuntu"\n# comment\nID=ubuntu\nVERSION_ID="22.04"\nID_LIKE="debian"\n'
        )
        self.assertEqual(parsed["ID"], "ubuntu")
        self.assertEqual(parsed["VERSION_ID"], "22.04")
        self.assertEqual(parsed["ID_LIKE"], "debian")

    def test_debian_family_profiles(self) -> None:
        ubuntu = normalize_os_profile(
            {"ID": "ubuntu", "VERSION_ID": "22.04", "ID_LIKE": "debian"}
        )
        self.assertEqual(ubuntu["os_family"], "debian")
        self.assertEqual(ubuntu["os_profile"], "ubuntu")
        self.assertEqual(ubuntu["package_manager"], "apt-get")
        self.assertTrue(ubuntu["supported"])

        debian = normalize_os_profile({"ID": "debian", "VERSION_ID": "12"})
        self.assertEqual(debian["os_family"], "debian")
        self.assertEqual(debian["os_profile"], "debian")

        derivative = normalize_os_profile(
            {"ID": "linuxmint", "VERSION_ID": "21", "ID_LIKE": "ubuntu debian"}
        )
        self.assertEqual(derivative["os_family"], "debian")
        self.assertEqual(derivative["package_manager"], "apt-get")

    def test_rhel_profiles_cover_centos7_and_centos9(self) -> None:
        centos7 = normalize_os_profile(
            {"ID": "centos", "VERSION_ID": "7", "ID_LIKE": "rhel fedora"}
        )
        self.assertEqual(centos7["os_family"], "rhel7")
        self.assertEqual(centos7["os_profile"], "centos7")
        self.assertEqual(centos7["package_manager"], "yum")

        centos9 = normalize_os_profile(
            {"ID": "centos", "VERSION_ID": "9", "ID_LIKE": "rhel fedora"}
        )
        self.assertEqual(centos9["os_family"], "rhel9")
        self.assertEqual(centos9["os_profile"], "centos9")
        self.assertEqual(centos9["package_manager"], "dnf")

        rocky9 = normalize_os_profile(
            {"ID": "rocky", "VERSION_ID": "9.3", "ID_LIKE": "rhel centos fedora"}
        )
        self.assertEqual(rocky9["os_family"], "rhel9")
        self.assertEqual(rocky9["os_profile"], "rocky9")

    def test_unknown_profile_is_unsupported(self) -> None:
        rhel8 = normalize_os_profile({"ID": "rhel", "VERSION_ID": "8.9"})
        self.assertEqual(rhel8["os_family"], "unknown")
        self.assertFalse(rhel8["supported"])
        self.assertEqual(rhel8["package_manager"], "unknown")

        empty = normalize_os_profile({})
        self.assertEqual(empty["os_family"], "unknown")
        self.assertFalse(empty["supported"])


if __name__ == "__main__":
    unittest.main()
