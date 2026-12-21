"""Fixture-only stdlib JUnit reporter for the synthetic regression_suite."""

import sys
import unittest
import xml.etree.ElementTree as ET

from .contract import observe


def main(case, report):
    test = unittest.FunctionTestCase(lambda: observe(case))
    result = unittest.TestResult()
    test.run(result)
    suite = ET.Element(
        "testsuite",
        tests=str(result.testsRun),
        errors=str(len(result.errors)),
        failures=str(len(result.failures)),
        skipped=str(len(result.skipped)),
    )
    row = ET.SubElement(suite, "testcase", name=case, classname="regression_suite")
    for _, failure in result.failures:
        ET.SubElement(row, "failure", type="AssertionError", message="AssertionError").text = failure
    for _, error in result.errors:
        ET.SubElement(row, "error", message=error.splitlines()[-1]).text = error
    ET.ElementTree(suite).write(report, encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
