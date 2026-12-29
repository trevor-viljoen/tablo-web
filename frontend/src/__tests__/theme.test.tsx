import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { ProfileMenu } from "../components/ProfileMenu"
import { getTheme, setTheme, startTheme } from "../theme"

const shown = () => document.documentElement.dataset.theme
let device: { matches: boolean; change: () => void }

beforeEach(() => {
  localStorage.clear()
  device = { matches: false, change: () => {} }
  vi.stubGlobal("matchMedia", () => ({
    get matches() { return device.matches },
    addEventListener: (_: string, listener: () => void) => { device.change = listener },
  }))
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it("follows the device until a theme is chosen", () => {
  startTheme()
  expect(shown()).toBe("dark")
  device.matches = true
  device.change()
  expect(shown()).toBe("light")

  setTheme("dark")
  device.change()
  expect(shown()).toBe("dark")
})

it("the account menu changes the theme and remembers it", () => {
  startTheme()
  render(<ProfileMenu email="a@b.c" devices={[]} activeSid={null} onLogout={() => {}} />)
  fireEvent.click(screen.getByTitle("Account"))
  const picker = screen.getByLabelText<HTMLSelectElement>("Theme")
  expect(picker.value).toBe("system")

  fireEvent.change(picker, { target: { value: "light" } })
  expect(shown()).toBe("light")
  expect(getTheme()).toBe("light")
})

it("still works when the browser blocks storage", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked") })
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked") })
  startTheme()
  expect(shown()).toBe("dark")
  setTheme("light")
  expect(shown()).toBe("light")
})
