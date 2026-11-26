import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "../lib/api";
import { Auth } from "./Auth";

vi.mock("../lib/api");
const a = vi.mocked(api);

describe("Auth", () => {
  it("has labelled fields with the right autocomplete hints", () => {
    render(<Auth onDone={vi.fn()} />);
    const email = screen.getByLabelText("Email");
    expect(email).toHaveAttribute("type", "email");
    expect(email).toHaveAttribute("autocomplete", "email");
    expect(email).toBeRequired();
    const password = screen.getByLabelText("Password");
    expect(password).toHaveAttribute("autocomplete", "current-password");
    expect(password).not.toHaveAttribute("minlength");
    expect(screen.queryByText("8–128 characters.")).not.toBeInTheDocument();
  });

  it("switches between logging in and creating an account", async () => {
    const user = userEvent.setup();
    render(<Auth onDone={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Create an account" }));
    expect(screen.getByRole("heading", { name: "Create Your Account" })).toBeInTheDocument();
    const password = screen.getByLabelText("Password");
    expect(password).toHaveAttribute("autocomplete", "new-password");
    expect(password).toHaveAttribute("minlength", "8");
    expect(password).toHaveAccessibleDescription("8–128 characters.");
    await user.click(screen.getByRole("button", { name: "Log in" }));
    expect(screen.getByRole("heading", { name: "Log In to Freeflow" })).toBeInTheDocument();
  });

  it("submits with Enter and shows a busy state until the request ends", async () => {
    let finish: () => void = () => undefined;
    a.login.mockReturnValue(new Promise<void>((resolve) => (finish = resolve)));
    const onDone = vi.fn();
    const user = userEvent.setup();
    render(<Auth onDone={onDone} />);
    await user.type(screen.getByLabelText("Email"), "me@x.co");
    await user.type(screen.getByLabelText("Password"), "password1{Enter}");
    const busy = await screen.findByRole("button", { name: "Signing In…" });
    expect(busy).toBeDisabled();
    expect(screen.getByLabelText("Email")).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: "Create an account" })).toBeDisabled();
    expect(onDone).not.toHaveBeenCalled();
    finish();
    await vi.waitFor(() => {
      expect(onDone).toHaveBeenCalledOnce();
    });
  });

  it("explains a failure, re-enables the form and focuses the password", async () => {
    a.login.mockRejectedValue(new Error('401 {"detail":"invalid credentials"}'));
    const user = userEvent.setup();
    render(<Auth onDone={vi.fn()} />);
    await user.type(screen.getByLabelText("Email"), "me@x.co");
    await user.type(screen.getByLabelText("Password"), "wrongwrong");
    await user.click(screen.getByRole("button", { name: "Log In" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email or password is incorrect");
    expect(screen.getByRole("button", { name: "Log In" })).toBeEnabled();
    expect(screen.getByLabelText("Password")).toHaveFocus();
  });

  it("clears the error when the mode changes and keeps the typed email", async () => {
    a.login.mockRejectedValue(new Error("500 boom"));
    const user = userEvent.setup();
    render(<Auth onDone={vi.fn()} />);
    await user.type(screen.getByLabelText("Email"), "me@x.co");
    await user.type(screen.getByLabelText("Password"), "password1");
    await user.click(screen.getByRole("button", { name: "Log In" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
    await user.click(screen.getByRole("button", { name: "Create an account" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Email")).toHaveValue("me@x.co");
  });
});
