/**
A text input control for typing in passwords and other confidential information.
Inputted characters are masked. The value of the input can still be retrieved via getValue, e.g.:

	buttonClick: function() {
		var password = this.$.passwordInput.getValue();
	}

Set revealable to put a Show/Hide control in the field, on the right, with
which the user can see what they typed:

	{kind: "PasswordInput", revealable: true}

The field goes back to masked when its value is set to "" and when it is
hidden; setRevealed(false) masks it from code. Leave revealable off where
the device is unlocked: those prompts stay masked.

Lunacy (patch 0018): revealable, from webOS-ports/enyo-1.0 4efd9b9.
*/
enyo.kind({
	name: "enyo.PasswordInput", 
	kind: enyo.Input,
	published: {
		//* Set to true to show a Show/Hide control in the field
		revealable: false,
		//* True while the password is shown as plain text; only when revealable
		revealed: false
	},
	//* @protected
	create: function() {
		this.inherited(arguments);
		this.setAutoCapitalize("lowercase");
		this.setSpellcheck(false);
		this.setAutocorrect(false);
		this.setAutoWordComplete(false);
		this.revealableChanged();
	},
	// A password is not capitalized, corrected, spell checked or completed,
	// whatever the app asks for. Revealed, the field is type="text", and then
	// these attributes are what keeps the keyboard from changing the password
	// or learning it.
	autoCapitalizeChanged: function() {
		this.autoCapitalize = "lowercase";
		this.inherited(arguments);
	},
	autocorrectChanged: function() {
		this.autocorrect = false;
		this.inherited(arguments);
	},
	spellcheckChanged: function() {
		this.spellcheck = false;
		this.inherited(arguments);
	},
	autoWordCompleteChanged: function() {
		this.autoWordComplete = false;
		this.inherited(arguments);
	},
	// The type is "password", or "text" while revealed, whatever inputType
	// says. It is set on the node, not by re-rendering, as Input does: an
	// <input> cannot take innerHTML.
	inputTypeChanged: function() {
		this.$.input.setAttribute("type", this.revealed ? "text" : "password");
	},
	revealableChanged: function() {
		if (this.revealable && !this.$.revealButton) {
			// Not chrome, so Input puts the field and the button in an
			// HFlexBox, as with SearchInput's icon. A tap on the button
			// leaves the focus in the field (Input.handleChromeMousedown).
			var rendered = this.hasNode();
			if (rendered) {
				// Drop the field's node while it is still our child: moved
				// into the HFlexBox it would keep the old, detached one.
				this.teardownChildren();
			}
			this.createComponent({name: "revealButton", kind: enyo.CustomButton,
				className: "enyo-label enyo-password-input-reveal", onclick: "revealClick"});
			if (rendered) {
				this.render();
			}
		}
		if (this.$.revealButton) {
			this.$.revealButton.setShowing(this.revealable);
		}
		this.setRevealed(false);
	},
	revealedChanged: function() {
		if (!this.$.input) {
			// showingChanged, from DomNode.create, before Input's chrome is made
			this.revealed = false;
			return;
		}
		this.revealed = Boolean(this.revealed && this.revealable);
		this.inputTypeChanged();
		// Keep what is typed out of the form history while it is plain text.
		this.$.input.setAttribute("autocomplete", this.revealed ? "off" : null);
		if (this.$.revealButton) {
			this.$.revealButton.setCaption(this.revealed ? enyo._$L("Hide") : enyo._$L("Show"));
		}
	},
	revealClick: function() {
		// A disabled field can still be masked, but not revealed.
		if (this.revealed || !this.disabled) {
			this.setRevealed(!this.revealed);
		}
		return true;
	},
	valueChanged: function() {
		this.inherited(arguments);
		if (!this.value) {
			this.setRevealed(false);
		}
	},
	showingChanged: function() {
		if (!this.showing) {
			this.setRevealed(false);
		}
		this.inherited(arguments);
	}
});
